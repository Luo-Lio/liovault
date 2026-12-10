"""``tools/md_preserve_check.py`` 的用例:枚举 compare 的各类差异,并在临时仓库上验集成。

矩阵按输入维度枚举:完全相同与空文本(空对空、空对有内容)、标记与标点增删(删星号、
破折号换标点、标题行插全角冒号、半角逗号归一化、全角冒号改半角、凭空插半角逗号)、
正文丢字改字加句、代码区改动
(围栏内、行内、围栏里的星号、片段序号)、多处违规只报第一处,以及临时 git 仓库上的
``blob_at`` / ``changed_markdown`` / 命令行入口。
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

from tools import md_preserve_check
from tools.md_preserve_check import blob_at, changed_markdown, compare

#: 本机没有 git 时,依赖仓库的用例整体跳过(纯函数用例照常跑)。
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="本机没有 git")


def run_git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    """在临时仓库里执行一条 git 命令(自带身份配置,不依赖全局设置)。

    Args:
        repo: 仓库目录。
        *args: git 子命令与参数。

    Returns:
        subprocess.CompletedProcess: 命令结果(文本模式,UTF-8 解码)。

    Raises:
        subprocess.CalledProcessError: 命令退出码非 0。
    """
    return subprocess.run(
        ["git", "-c", "user.email=test@example.com", "-c", "user.name=测试", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def write_text(path: pathlib.Path, text: str) -> pathlib.Path:
    """按原样写入文本并返回路径。

    Args:
        path: 目标文件路径。
        text: 文件内容,UTF-8 写入。

    Returns:
        pathlib.Path: 写入的文件路径。

    说明:
        ``newline=""`` 关掉 Windows 上的 ``\\n`` → ``\\r\\n`` 转换,使工作区内容与
        git 里存的内容逐字一致,``blob_at`` 的返回值才能直接与写入的文本相比。
    """
    path.write_text(text, encoding="utf-8", newline="")
    return path


def make_repo(tmp_path: pathlib.Path) -> pathlib.Path:
    """建一个空仓库目录并 ``git init``。

    Args:
        tmp_path: pytest 的临时目录。

    Returns:
        pathlib.Path: ``<tmp_path>/repo``。

    Raises:
        subprocess.CalledProcessError: git init 失败。
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q")
    return repo


# --- 检查 A / 检查 B:纯函数矩阵 ---------------------------------------------------


def test_compare_identical_is_ok() -> None:
    """完全相同:合格、无不合格原因,摘要为"正文无改动"。"""
    text = "第一段。\n\n**重点** 与 `代码`。\n"
    report = compare(text, text)
    assert report.problems == []
    assert report.ok is True
    assert report.summary == "改动摘要:正文无改动"


def test_compare_two_empty_strings_is_ok() -> None:
    """空字符串对空字符串:合格(两份都没有内容)。"""
    report = compare("", "")
    assert report.problems == []
    assert report.ok is True


@pytest.mark.parametrize("before,after", [("", "abc\n"), ("abc\n", "")])
def test_compare_empty_against_content_fails(before: str, after: str) -> None:
    """空字符串与有内容的文本相比:不合格(丢字的极端:整篇凭空多出或被删掉)。"""
    report = compare(before, after)
    assert report.ok is False
    assert len(report.problems) == 1
    assert "检查 B 不合格" in report.problems[0]


def test_compare_removing_bold_markers_is_ok() -> None:
    """只删星号(``**x**`` → ``x``):合格,摘要报出删除的星号个数。"""
    report = compare("**x**\n", "x\n")
    assert report.ok is True
    assert "删除星号 4 个" in report.summary


def test_compare_dash_to_comma_is_ok() -> None:
    """只把 ``——`` 换成全角逗号(连两侧空白一起消失):合格。"""
    report = compare("甲 —— 乙\n", "甲，乙\n")
    assert report.ok is True
    assert "破折号换成标点 1 处" in report.summary


def test_compare_title_dash_to_colon_is_ok() -> None:
    """标题行里插全角冒号(``## A —— B`` → ``## A：B``):合格。"""
    report = compare("## A —— B\n", "## A：B\n")
    assert report.ok is True
    assert "破折号换成标点 1 处" in report.summary


def test_compare_dropped_character_fails() -> None:
    """丢字(``abc`` → ``ac``):不合格,报出 delete 类型差异。"""
    report = compare("abc\n", "ac\n")
    assert report.ok is False
    assert "delete" in report.problems[0]


def test_compare_changed_character_fails() -> None:
    """改字(``abc`` → ``abd``):不合格,报出 replace 类型差异。"""
    report = compare("abc\n", "abd\n")
    assert report.ok is False
    assert "replace" in report.problems[0]


def test_compare_added_sentence_fails() -> None:
    """多加一句话:不合格,报出 insert 类型差异。"""
    report = compare("第一句。\n", "第一句。第二句。\n")
    assert report.ok is False
    assert "insert" in report.problems[0]


def test_compare_half_width_comma_to_full_width_is_ok() -> None:
    """半角逗号归一化成全角(``中文,后`` → ``中文，后``):合格 —— 这正是标点归一化的动作。"""
    report = compare("中文,后\n", "中文，后\n")
    assert report.ok is True


def test_compare_inserting_half_width_comma_fails() -> None:
    """凭空插入半角逗号(``中文后`` → ``中文,后``):不合格 —— 插入白名单里没有半角逗号。"""
    report = compare("中文后\n", "中文,后\n")
    assert report.ok is False
    assert "检查 B 不合格" in report.problems[0]


def test_compare_full_width_colon_to_half_width_is_ok() -> None:
    """全角冒号改半角(``标题：副题`` → ``标题:副题``):合格 —— 冒号宽度跟随文档集房规。"""
    report = compare("标题：副题\n", "标题:副题\n")
    assert report.ok is True


def test_compare_reports_only_first_violation() -> None:
    """多处违规只报第一处(报出的是靠前那处差异,插入的句子不再出现)。"""
    report = compare("abc\n", "abd\nxyz\n")
    assert report.ok is False
    assert len(report.problems) == 1
    assert "删除 'c'" in report.problems[0]


@pytest.mark.parametrize(
    "before,after",
    [
        ("```\ncode\n```\n", "```\ncode!\n```\n"),
        ("前文 `x` 后文\n", "前文 `y` 后文\n"),
    ],
)
def test_compare_code_change_fails_with_index(before: str, after: str) -> None:
    """代码区改一个字符(围栏内 / 行内代码):检查 A 不合格,并报出片段序号。"""
    report = compare(before, after)
    assert report.ok is False
    assert "检查 A 不合格" in report.problems[0]
    assert "第 1 个片段" in report.problems[0]


def test_compare_star_change_inside_fence_fails() -> None:
    """围栏代码块里删掉一个星号:那是代码区,检查 A 不合格。"""
    report = compare("```\n**x**\n```\n", "```\n*x**\n```\n")
    assert report.ok is False
    assert "检查 A 不合格" in report.problems[0]


def test_compare_missing_code_fragment_fails() -> None:
    """代码片段少了(整块围栏被删):检查 A 不合格,并报出少了几个片段。"""
    report = compare("正文。\n\n```\ncode\n```\n", "正文。\n")
    assert report.ok is False
    assert "代码区少了" in report.problems[0]


def test_compare_extra_code_fragment_fails() -> None:
    """代码片段多了(凭空加一段行内代码):检查 A 不合格,并报出多了几个片段。"""
    report = compare("正文。\n", "正文 `x`。\n")
    assert report.ok is False
    assert "代码区多了" in report.problems[0]


def test_compare_prose_only_change_keeps_code_ok() -> None:
    """改动只在代码区之外的正文:检查 A 合格,整体判合格。"""
    before = "```\ncode\n```\n\n正文 `x` 与 **重点**。\n"
    after = "```\ncode\n```\n\n正文 `x` 与 重点。\n"
    report = compare(before, after)
    assert report.problems == []
    assert report.ok is True


# --- git 取旧版:临时仓库上的集成 --------------------------------------------------


@needs_git
def test_blob_at_and_compare_on_temp_repo(tmp_path: pathlib.Path) -> None:
    """临时仓库:``blob_at`` 取到旧版,``compare`` 对标记改动判合格、对丢字判不合格。"""
    repo = make_repo(tmp_path)
    original = "## A —— B\n\n**重点** 说明。\n"
    doc = write_text(repo / "doc.md", original)
    run_git(repo, "add", "doc.md")
    run_git(repo, "commit", "-q", "-m", "初稿")

    after = "## A：B\n\n重点 说明。\n"
    write_text(doc, after)
    old = blob_at("HEAD", doc, repo)
    assert old == original
    assert compare(old, after).ok is True

    broken = "## A：B\n\n重点 说。\n"  # 比 after 少一个"明"字
    report = compare(old, broken)
    assert report.ok is False
    assert "检查 B 不合格" in report.problems[0]

    fresh = write_text(repo / "new.md", "新文件。\n")
    assert blob_at("HEAD", fresh, repo) is None
    assert blob_at("HEAD", tmp_path / "outside.md", repo) is None


@needs_git
def test_changed_markdown_lists_modified_and_added_md(tmp_path: pathlib.Path) -> None:
    """改动清单:只含 ``.md``,新增计入,非 md 与删除不计入。"""
    repo = make_repo(tmp_path)
    doc = write_text(repo / "doc.md", "初稿。\n")
    note = write_text(repo / "note.txt", "初稿。\n")
    gone = write_text(repo / "gone.md", "待删。\n")
    run_git(repo, "add", "doc.md", "note.txt", "gone.md")
    run_git(repo, "commit", "-q", "-m", "初稿")

    write_text(doc, "改过。\n")
    write_text(note, "改过。\n")
    gone.unlink()
    write_text(repo / "new.md", "新增。\n")
    run_git(repo, "add", "new.md")

    listed = [path.name for path in changed_markdown("HEAD", repo)]
    assert listed == ["doc.md", "new.md"]


@needs_git
def test_changed_markdown_bad_rev_raises(tmp_path: pathlib.Path) -> None:
    """rev 不存在时抛 ``RuntimeError``,消息取自 git 的 stderr。"""
    repo = make_repo(tmp_path)
    with pytest.raises(RuntimeError):
        changed_markdown("nope", repo)


@needs_git
def test_main_reports_ok_skip_and_failure(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """命令行入口在临时仓库上:一份合格、一份新增跳过、一份丢字不合格,退出码 1。"""
    repo = make_repo(tmp_path)
    doc = write_text(repo / "doc.md", "**重点** 说明。\n")
    bad = write_text(repo / "bad.md", "第一句。\n")
    run_git(repo, "add", "doc.md", "bad.md")
    run_git(repo, "commit", "-q", "-m", "初稿")

    write_text(doc, "重点 说明。\n")
    write_text(bad, "第一。\n")
    write_text(repo / "new.md", "新增。\n")
    run_git(repo, "add", "new.md")

    monkeypatch.setattr(md_preserve_check, "REPO_ROOT", repo)
    exit_code = md_preserve_check.main(["--rev", "HEAD"])
    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 1
    assert lines[0].startswith("bad.md | 差异 | 检查 B 不合格")
    assert lines[1].startswith("doc.md | OK | 改动摘要:")
    assert lines[2] == "new.md | 跳过 | 新增,无可比对基线"
    assert lines[3] == "检查 2 份,合格 1 份,不合格 1 份,跳过 1 份"

    # 显式给出文件路径时只检查这一份,全合格则退出码 0。
    assert md_preserve_check.main(["--rev", "HEAD", str(doc)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "检查 1 份,合格 1 份,不合格 0 份,跳过 0 份"
