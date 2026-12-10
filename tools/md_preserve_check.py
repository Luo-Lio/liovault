"""Markdown 保全校验:比对改动前后两份文本,证明正文只动了标记、代码区一字未变。

改文档行文(压加粗配额、把破折号换成逗号、归一化标点)时,**只应增删标记,不该丢字
改字**。本工具把这条前提做成机械校验:取改动前(git 某个 rev)与改动后(工作区)两份
文本逐份比对,把差异落在哪里报出来。

本工具是全局 PowerShell 版 ``md-preserve-check.ps1`` 在本仓库的 Python 孪生:两者都拿
"改动前 / 改动后"两份文本比对,口径相同 —— 代码区
(围栏代码块与行内代码)必须逐字未变,正文只允许增删标记。剔除代码区与取代码片段的
口径全部复用 :mod:`tools.md_common`,本模块不另定义正则。

两项检查:

- **检查 A · 代码区逐字未变**:按出现顺序取出两份文本的全部代码片段
  (:func:`tools.md_common.code_bits`),要求逐项相等;片段数变了(少了或多了)同样
  算不合格;
- **检查 B · 正文只动标记与标点**:对剔除代码区后的正文(:func:`tools.md_common.prose_of`)
  逐段比对(:class:`difflib.SequenceMatcher`,``autojunk=False``),允许的差异只有两
  类 —— 删掉的内容去掉 ``*``、``——``、半角逗号、全角冒号与空白后必须为空(只删了
  标记,或把半角逗号 / 全角冒号换成了别的标点),插入的内容去掉 ``，``、``：``、``:``
  与空白后必须为空(只补了标点)。其余任何增删(丢字、改字、加句子)都算不合格。
  **插入白名单里没有半角逗号**:半角逗号换成全角可以,凭空插一个半角逗号判不合格 ——
  对外文档不得混用半角逗号。

适用前提:这次改动本就应该"只动标记"。若改动确实要改字(改措辞、补事实),本工具会
如实报出差异 —— 那是提醒,不是要求把字改回去。

用法::

    python tools/md_preserve_check.py                  # 比对工作区相对 HEAD 有改动的 *.md
    python tools/md_preserve_check.py --rev HEAD~1     # 比对上一个提交与工作区
    python tools/md_preserve_check.py README.md docs/technical/architecture.md

退出码:没有不合格 0,存在不合格 1;该 rev 下不存在的文件(新增)记"跳过",不计不合格。

本机运行提示:Python 的 stdout 默认按 GBK 编码,而 opencode 的 shell 按 UTF-8 解码
子进程输出,直接跑会看到乱码。运行前设 ``$env:PYTHONIOENCODING='utf-8'``。
"""

from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: 发布目录(本文件在 ``<工作区>/LioVault/tools/`` 下,故上推两级)。
PUBLISH_ROOT = Path(__file__).resolve().parents[1]
#: 工作区根;Git 元数据与发布目录同级的本机目录都位于此处。
REPO_ROOT = PUBLISH_ROOT.parent

# 直接以脚本方式运行(python tools/md_preserve_check.py)时,``sys.path[0]`` 是 ``tools/``
# 而不是仓库根,``tools.md_common`` 会导入失败,故补上仓库根;作为模块导入(测试或
# 其它脚本)时仓库根已在路径上,这里不生效。除此之外本模块导入时不做任何事。
if str(PUBLISH_ROOT) not in sys.path:
    sys.path.insert(0, str(PUBLISH_ROOT))

from tools.md_common import code_bits, prose_of

#: 报告里单段内容最多显示的字符数,超出即截断。
CLIP_LEN = 60
#: 片段清单里最多列出的条数,超出只报总数。
MAX_LISTED = 3
#: 删除侧允许出现的字符(标记与可被换掉的标点):星号、破折号、半角逗号、全角冒号
#: 与空白。删掉半角逗号或全角冒号是"标点归一化"的常规动作,不算丢字。
DELETABLE = re.compile(r"[\s*—,：]")
#: 插入侧允许出现的字符(标点):全角逗号、冒号(全角或半角)与空白。
#: 半角逗号**不在**白名单里:对外文档不得混用半角逗号,凭空插一个即判不合格。
INSERTABLE = re.compile(r"[\s，：:]")


@dataclass
class Report:
    """单份文件的保全校验结果。

    Attributes:
        problems: 不合格原因列表,为空即合格;每项对应一处检查(先检查 A 后检查 B)。
        summary: 改动摘要,说明这次改动在正文上动了什么。
    """

    problems: list[str]
    summary: str

    @property
    def ok(self) -> bool:
        """是否合格。

        Returns:
            bool: 没有不合格原因即 True。
        """
        return not self.problems


def clip(text: str, limit: int = CLIP_LEN) -> str:
    """把文本截断到 ``limit`` 个字符。

    Args:
        text: 待截断的文本。
        limit: 保留的字符数上限。

    Returns:
        str: 未超长时原样返回;超长时取前 ``limit`` 个字符再加 ``…``。
    """
    return text if len(text) <= limit else text[:limit] + "…"


def describe(text: str) -> str:
    """把一段内容渲染成报告里可安全放在一行里的片段。

    Args:
        text: 待显示的内容。

    Returns:
        str: 截断后的 ``repr``。换行与制表符被转义,故一段内容不会把"逐份一行"的
        报告拆成多行。
    """
    return repr(clip(text))


def describe_list(items: list[str]) -> str:
    """把片段清单渲染成一行文字。

    Args:
        items: 片段列表(按出现顺序)。

    Returns:
        str: 各片段以 ``、`` 相连;超过 :data:`MAX_LISTED` 条时只列前几条并报总数。
    """
    shown = "、".join(describe(item) for item in items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        shown += f" 等 {len(items)} 个"
    return shown


def first_code_difference(before_bits: list[str], after_bits: list[str]) -> str | None:
    """找出两份代码片段列表的第一处差异(检查 A)。

    Args:
        before_bits: 改动前的代码片段(:func:`tools.md_common.code_bits`)。
        after_bits: 改动后的代码片段。

    Returns:
        str | None: 第一处差异的说明;逐项相等且条数相同时返回 ``None``。

    复杂度:
        时间 O(min(n, m)),n / m 为两份片段数;空间 O(1)。
    """
    for index, (before, after) in enumerate(zip(before_bits, after_bits, strict=False), start=1):
        if before != after:
            return (
                f"检查 A 不合格:代码区第 {index} 个片段被改动,"
                f"改动前 {describe(before)},改动后 {describe(after)}"
            )
    if len(after_bits) < len(before_bits):
        missing = before_bits[len(after_bits) :]
        start = len(after_bits) + 1
        return f"检查 A 不合格:代码区少了 {len(missing)} 个片段,改动前第 {start} 个起为 {describe_list(missing)}"
    if len(after_bits) > len(before_bits):
        extra = after_bits[len(before_bits) :]
        start = len(before_bits) + 1
        return f"检查 A 不合格:代码区多了 {len(extra)} 个片段,改动后第 {start} 个起为 {describe_list(extra)}"
    return None


def compare_prose(before: str, after: str) -> tuple[str | None, str]:
    """比对两段正文,给出第一处违规差异与改动摘要(检查 B)。

    Args:
        before: 改动前的正文(已剔除代码区)。
        after: 改动后的正文。

    Returns:
        tuple[str | None, str]: 第一处违规差异的说明(全部差异都合规时为 ``None``);
        以及改动摘要,形如 ``改动摘要:改动 2 段,删除星号 4 个,破折号换成标点 1 处``。

    复杂度:
        空间 O(n + m),n / m 为两段正文的长度;时间在文档量级上近似线性(difflib
        的最坏情形为平方级,对单份文档无影响)。
    """
    opcodes = difflib.SequenceMatcher(autojunk=False, a=before, b=after).get_opcodes()
    problem: str | None = None
    changed = 0
    stars = 0
    dashes = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            continue
        changed += 1
        deleted = before[i1:i2]
        inserted = after[j1:j2]
        stars += deleted.count("*")
        if DELETABLE.sub("", deleted) == "" and INSERTABLE.sub("", inserted) == "":
            if tag == "replace" and any(char in inserted for char in "，：:"):
                dashes += deleted.count("——")
            continue
        if problem is None:
            problem = (
                f"检查 B 不合格:正文第 {i1} 字符起为 {tag} 类型差异,"
                f"删除 {describe(deleted)},插入 {describe(inserted)}"
            )
    if changed == 0:
        return problem, "改动摘要:正文无改动"
    return problem, f"改动摘要:改动 {changed} 段,删除星号 {stars} 个,破折号换成标点 {dashes} 处"


def compare(before: str, after: str) -> Report:
    """比对改动前后两份文本,给出保全校验结果。

    Args:
        before: 改动前文本(例如某个 rev 下的文件内容)。
        after: 改动后文本(例如工作区文件内容)。

    Returns:
        Report: ``problems`` 为不合格原因列表(两项检查各自只报第一处差异),
        ``summary`` 为正文改动摘要。
    """
    problems: list[str] = []
    code_problem = first_code_difference(code_bits(before), code_bits(after))
    if code_problem is not None:
        problems.append(code_problem)
    prose_problem, summary = compare_prose(prose_of(before), prose_of(after))
    if prose_problem is not None:
        problems.append(prose_problem)
    return Report(problems=problems, summary=summary)


def blob_at(rev: str, path: Path, repo_root: Path) -> str | None:
    """取某个 rev 下的一份文件内容。

    Args:
        rev: git 版本(分支、标签、``HEAD~1`` 等)。
        path: 文件路径(绝对或相对当前工作目录)。
        repo_root: 仓库根,git 命令在此目录下执行。

    Returns:
        str | None: 文件内容;该 rev 下没有这份文件(新增文件、路径不在仓库内、
        rev 不存在)时返回 ``None``。

    Raises:
        OSError: git 可执行文件缺失或无法启动。
    """
    try:
        relative = path.resolve().relative_to(repo_root.resolve())
    except ValueError:
        return None
    result = subprocess.run(
        ["git", "show", f"{rev}:{relative.as_posix()}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result.stdout if result.returncode == 0 else None


def changed_markdown(rev: str, repo_root: Path) -> list[Path]:
    """列出相对 ``rev`` 有改动的 ``.md`` 文件(含新增与重命名,不含删除)。

    Args:
        rev: 用作基线的 git 版本。
        repo_root: 仓库根,git 命令在此目录下执行。

    Returns:
        list[Path]: 绝对路径列表,按路径排序。

    Raises:
        RuntimeError: git 命令失败(rev 不存在、目录不是仓库等),消息取自 stderr。
        OSError: git 可执行文件缺失或无法启动。

    说明:
        ``-c core.quotepath=false`` 不可省:少了它,含中文的路径会被转义成
        ``\\345\\211\\247...`` 形态,后续既取不到文件也读不出来。
    """
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=ACMR", rev],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git diff 失败: {rev}")
    names = [line for line in result.stdout.splitlines() if line.strip().lower().endswith(".md")]
    return sorted(repo_root / name for name in names)


def display_name(path: Path, root: Path) -> str:
    """给出报告里显示的文件名:在仓库内显示相对路径,否则原样显示。

    Args:
        path: 文件路径。
        root: 仓库根。

    Returns:
        str: 相对 ``root`` 的路径;不在 ``root`` 下时返回原路径。
    """
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 含 ``--rev`` 与位置参数 ``paths`` 的解析器。
    """
    parser = argparse.ArgumentParser(
        description="比对改动前后两份 Markdown,证明正文只动了标记、代码区一字未变。",
    )
    parser.add_argument(
        "--rev",
        default="HEAD",
        metavar="版本",
        help="改动前的 git 版本(默认 HEAD);不传文件参数时用它列出有改动的 *.md。",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="路径",
        help="要检查的文件;省略时取相对 --rev 有改动的 *.md。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口:逐份比对并打印报告。

    Args:
        argv: 参数列表;``None`` 时取 ``sys.argv[1:]``。

    Returns:
        int: 没有不合格 0,存在不合格 1。

    Raises:
        RuntimeError: 需要自动列出改动文件、而 git 命令失败时。
        OSError: 待检查的工作区文件读不出来。
    """
    args = build_parser().parse_args(argv)
    targets = [Path(item) for item in args.paths] if args.paths else changed_markdown(args.rev, REPO_ROOT)

    lines: list[str] = []
    checked = ok_count = failed = skipped = 0
    for path in targets:
        label = display_name(path, REPO_ROOT)
        before = blob_at(args.rev, path, REPO_ROOT)
        if before is None:
            skipped += 1
            lines.append(f"{label} | 跳过 | 新增,无可比对基线")
            continue
        report = compare(before, path.read_text(encoding="utf-8"))
        checked += 1
        if report.ok:
            ok_count += 1
            lines.append(f"{label} | OK | {report.summary}")
        else:
            failed += 1
            lines.append(f"{label} | 差异 | " + "；".join(report.problems))
    lines.append(f"检查 {checked} 份,合格 {ok_count} 份,不合格 {failed} 份,跳过 {skipped} 份")
    print("\n".join(lines))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
