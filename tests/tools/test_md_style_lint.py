"""``tools/md_style_lint.py`` 的用例:逐项覆盖六个指标与命令行判定。

矩阵按输入维度枚举:空文件与纯空白、代码区(围栏与行内)、表格行、两条密度的阈值
边界(恰好等于上限 / 刚好超一个)、落单星号与分隔线、围栏不配对、半角逗号与数字
千分位、目录递归与去重、命令行退出码与默认路径。
"""

from __future__ import annotations

import pathlib

import pytest

from tools.md_style_lint import HEADER, main, measure


def write_md(directory: pathlib.Path, name: str, text: str) -> pathlib.Path:
    """把文本写成 ``directory/name`` 并返回路径。

    Args:
        directory: 目标目录(须已存在)。
        name: 文件名。
        text: 文件内容,UTF-8 写入。

    Returns:
        pathlib.Path: 写入的文件路径。
    """
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def prose_text(chars: int, bold: int = 0, dash: int = 0) -> str:
    """构造正文字数恰好为 ``chars`` 的正文,内含指定数量的加粗与破折号。

    Args:
        chars: 目标正文字数(非空白字符个数)。
        bold: 加粗跨度个数,每个占 6 个字(``**粗**字``)。
        dash: 破折号个数,每个占 2 个字。

    Returns:
        str: 正文文本,末尾带一个换行。

    复杂度:
        时间与空间 O(chars)。
    """
    used = 6 * bold + 2 * dash
    assert 0 <= used <= chars, "加粗与破折号占用的字数不能超过目标字数"
    parts = ["**粗**字" for _ in range(bold)]
    parts += ["——" for _ in range(dash)]
    parts.append("字" * (chars - used))
    return "".join(parts) + "\n"


def test_measure_empty_file(tmp_path: pathlib.Path) -> None:
    """空文件:正文字数为 0,各项计数为 0,判为合格。"""
    row = measure(write_md(tmp_path, "empty.md", ""))
    assert row["chars"] == 0
    assert row["bold"] == 0
    assert row["bold_per_1k"] == 0.0
    assert row["dash"] == 0
    assert row["dash_per_1k"] == 0.0
    assert row["half_comma"] == 0
    assert row["stray"] == 0
    assert row["reasons"] == []
    assert row["ok"] is True


def test_measure_whitespace_only(tmp_path: pathlib.Path) -> None:
    """只有空白与换行的文件:正文字数为 0,判为合格。"""
    row = measure(write_md(tmp_path, "blank.md", "\n\n   \n\t\n"))
    assert row["chars"] == 0
    assert row["ok"] is True


def test_measure_ignores_fenced_code(tmp_path: pathlib.Path) -> None:
    """围栏代码块里的加粗与破折号不计入,围栏两行算配对。"""
    text = "正文一段。\n\n```python\n**加粗** —— 破折号\n```\n"
    row = measure(write_md(tmp_path, "fence.md", text))
    assert row["bold"] == 0
    assert row["dash"] == 0
    assert row["fence"] == 2
    assert row["paired"] is True
    assert row["ok"] is True


def test_measure_ignores_inline_code(tmp_path: pathlib.Path) -> None:
    """行内代码里的加粗与破折号不计入。"""
    row = measure(write_md(tmp_path, "inline.md", "正文里的 `**x**` 与 `——` 都不计入。\n"))
    assert row["bold"] == 0
    assert row["dash"] == 0
    assert row["ok"] is True


def test_measure_counts_bold_in_table_row(tmp_path: pathlib.Path) -> None:
    """表格行里的加粗照常计入(口径不分表格与正文)。"""
    row = measure(
        write_md(tmp_path, "table.md", "| 列 | 说明 |\n| --- | --- |\n| **重点** | 正文 |\n")
    )
    assert row["bold"] == 1


def test_measure_bold_at_limit_is_ok(tmp_path: pathlib.Path) -> None:
    """加粗数恰好等于正文字数 × 8/1000(密度 8.0)时合格。"""
    row = measure(write_md(tmp_path, "bold-limit.md", prose_text(1000, bold=8)))
    assert row["chars"] == 1000
    assert row["bold"] == 8
    assert row["bold_per_1k"] == 8.0
    assert row["reasons"] == []
    assert row["ok"] is True


def test_measure_bold_over_limit_fails(tmp_path: pathlib.Path) -> None:
    """加粗比上限多一个(密度 9.0)即不合格。"""
    row = measure(write_md(tmp_path, "bold-over.md", prose_text(1000, bold=9)))
    assert row["bold_per_1k"] == 9.0
    assert row["ok"] is False
    assert any("加粗" in reason for reason in row["reasons"])


def test_measure_dash_at_limit_is_ok(tmp_path: pathlib.Path) -> None:
    """破折号密度恰好 2.0 时合格。"""
    row = measure(write_md(tmp_path, "dash-limit.md", prose_text(1000, dash=2)))
    assert row["chars"] == 1000
    assert row["dash"] == 2
    assert row["dash_per_1k"] == 2.0
    assert row["ok"] is True


def test_measure_dash_over_limit_fails(tmp_path: pathlib.Path) -> None:
    """破折号比上限多一个(密度 3.0)即不合格。"""
    row = measure(write_md(tmp_path, "dash-over.md", prose_text(1000, dash=3)))
    assert row["dash_per_1k"] == 3.0
    assert row["ok"] is False
    assert any("破折号" in reason for reason in row["reasons"])


def test_measure_stray_star_from_bold_inline_code(tmp_path: pathlib.Path) -> None:
    """``**`code`**`` 剔掉行内代码后成为 ``****``,是落单星号。"""
    row = measure(write_md(tmp_path, "stray.md", "**`code`**\n"))
    assert row["stray"] == 1
    assert row["ok"] is False
    assert any("落单星号" in reason for reason in row["reasons"])


def test_measure_single_star_is_not_stray(tmp_path: pathlib.Path) -> None:
    """列表项符号 ``*`` 是单个星号,不算落单星号。"""
    row = measure(write_md(tmp_path, "list.md", "* 第一项\n* 第二项\n"))
    assert row["stray"] == 0
    assert row["ok"] is True


def test_measure_rule_line_is_not_stray(tmp_path: pathlib.Path) -> None:
    """整行只有星号的分隔线不算落单星号(带缩进的分隔线也不算)。"""
    row = measure(write_md(tmp_path, "rule.md", "上文\n\n***\n\n下文\n\n  ***\n\n收尾\n"))
    assert row["stray"] == 0
    assert row["ok"] is True


def test_measure_unpaired_fence_fails(tmp_path: pathlib.Path) -> None:
    """只有一个围栏时判围栏不配对。"""
    row = measure(write_md(tmp_path, "fence-open.md", "正文\n\n```\ncode\n"))
    assert row["fence"] == 1
    assert row["paired"] is False
    assert row["ok"] is False
    assert any("围栏" in reason for reason in row["reasons"])


def test_measure_half_width_comma_after_chinese_fails(tmp_path: pathlib.Path) -> None:
    """中文后紧跟半角逗号判不合格。"""
    row = measure(write_md(tmp_path, "comma.md", "第一项,第二项\n"))
    assert row["half_comma"] == 1
    assert row["ok"] is False
    assert any("半角逗号" in reason for reason in row["reasons"])


def test_measure_thousands_separator_is_ok(tmp_path: pathlib.Path) -> None:
    """数字千分位 ``1,171`` 前面是数字,不算中文标点混用。"""
    row = measure(write_md(tmp_path, "thousands.md", "共 1,171 个文件。\n"))
    assert row["half_comma"] == 0
    assert row["ok"] is True


def test_main_directory_recursion(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """目录递归:一份合格、一份不合格时,表头、汇总行与退出码都反映出来。"""
    root = tmp_path / "docs"
    (root / "nested").mkdir(parents=True)
    write_md(root, "ok.md", "正文一段。\n")
    write_md(root / "nested", "bad.md", "第一项,第二项\n")
    assert main([str(root)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == HEADER
    assert len(lines) == 4
    assert lines[-1] == "检查 2 份,不合格 1 份"


def test_main_deduplicates_overlapping_targets(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """同一个文件既直接给出、又落在给定目录里时只算一份。"""
    path = write_md(tmp_path, "ok.md", "正文一段。\n")
    assert main([str(tmp_path), str(path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "检查 1 份,不合格 0 份"


def test_main_empty_directory(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """目录里没有 .md 时汇总为 0 份,退出码 0。"""
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "检查 0 份,不合格 0 份"


def test_main_exit_code_zero_when_all_ok(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """全合格时退出码 0。"""
    path = write_md(tmp_path, "ok.md", "正文一段。\n")
    assert main([str(path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "检查 1 份,不合格 0 份"


def test_main_exit_code_one_when_failed(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
) -> None:
    """有不合格文件时退出码 1。"""
    path = write_md(tmp_path, "bad.md", "第一项,第二项\n")
    assert main([str(path)]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "检查 1 份,不合格 1 份"


def test_main_missing_path_raises(tmp_path: pathlib.Path) -> None:
    """路径不存在时直接抛 ``FileNotFoundError``(参数错误不做包装)。"""
    with pytest.raises(FileNotFoundError):
        main([str(tmp_path / "missing.md")])


def test_main_default_targets_repo_docs(capsys: pytest.CaptureFixture) -> None:
    """不传参数时以仓库根为准扫描,至少扫到一份文件(不锁死具体份数)。"""
    exit_code = main([])
    summary = capsys.readouterr().out.splitlines()[-1]
    assert summary.startswith("检查 ")
    total = int(summary.split("检查 ")[1].split(" 份")[0])
    failed = int(summary.split("不合格 ")[1].split(" 份")[0])
    assert total > 0
    assert exit_code == (1 if failed else 0)
