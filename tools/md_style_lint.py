"""Markdown 行文约束的机械尺子:按千正文字统计加粗与破折号,并体检标点与标记。

本工具是全局 ``AGENTS.md``《文档行文约束》在本仓库的落地检查,与全局 PowerShell 版
``md-style-lint.ps1`` 是同一把尺子的两个孪生:
两者都**先剔除围栏代码块与行内代码**再统计,密度都按"每千正文字"归一,阈值也相同
(加粗 ≤ 8 处/千字、破折号 ≤ 2 处/千字)。剔除代码区与数正文字数的口径全部复用
:mod:`tools.md_common`,本模块不另定义正则。

与全局脚本的差别:本工具在**逗号**上口径更窄 —— 只数"紧跟中文字符"的半角逗号
(数字千分位如 ``1,171`` 不计入),而全局脚本默认把任何半角逗号都算进它的"标点混用"
判据(两种逗号都占不到 90% 即违规,严格档另有 ``-RequireFullWidthComma`` 与
``-RequireHalfWidthComma``)。本工具另加两项全局脚本没有的检查:落单星号与围栏配对。

六个指标(前五项参与判定):

- **正文字数**:剔除代码区后非空白字符的个数,是两条密度指标的公共分母;
- **加粗**:正文里 ``**...**`` 的对数;密度 = 加粗数 / 正文字数 × 1000,上限
  :data:`MAX_BOLD_PER_1000`。表格行里的加粗同样计入(口径不分表格与正文);
- **破折号**:正文里 ``——`` 的个数,密度算法同上,上限 :data:`MAX_DASH_PER_1000`;
- **半角逗号**:正文里**紧跟中文字符**的半角逗号(``[\\u4e00-\\u9fff],``)。数字千分位
  如 ``1,171`` 前面是数字,不会命中;
- **落单星号**:剔除加粗跨度后仍长于一个字符的星号串(``**`code`**`` 剔掉行内代码后
  成为 ``****``,即属此列);整行只有星号的 Markdown 分隔线(``***``)不算;
- **围栏**:原文里以 ``` 开头的行数(允许前导空白),奇数即"围栏不配对"。

判定:任一项命中,该文件即不合格。两条密度与全局脚本一致,比较的是报告里显示的
四舍五入值(一位小数),不会出现"显示 8.0 却被判不合格"。

用法::

    python tools/md_style_lint.py                       # 默认检查 docs/ 与仓库根 README.md
    python tools/md_style_lint.py README.md
    python tools/md_style_lint.py docs/technical

退出码:全部合格 0,存在不合格文件 1。

本机运行提示:Python 的 stdout 默认按 GBK 编码,而 opencode 的 shell 按 UTF-8 解码
子进程输出,直接跑会看到乱码。运行前设 ``$env:PYTHONIOENCODING='utf-8'``(本仓库其它
工具同理),或只取退出码。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: 发布目录(本文件在 ``<工作区>/LioVault/tools/`` 下,故上推两级)。
REPO_ROOT = Path(__file__).resolve().parents[1]

# 直接以脚本方式运行(python tools/md_style_lint.py)时,``sys.path[0]`` 是 ``tools/``
# 而不是仓库根,``tools.md_common`` 会导入失败,故补上仓库根;作为模块导入(测试或
# 其它脚本)时仓库根已在路径上,这里不生效。除此之外本模块导入时不做任何事。
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.md_common import (
    BOLD,
    RULE,
    STAR_RUN,
    bold_count,
    line_at,
    prose_chars,
    prose_index,
    prose_of,
)

#: 加粗密度上限,单位"处/千正文字";与全局 md-style-lint.ps1 的 -MaxBold 默认值一致。
MAX_BOLD_PER_1000 = 8
#: 破折号密度上限,单位"个/千正文字";与全局 md-style-lint.ps1 的 -MaxDash 默认值一致。
MAX_DASH_PER_1000 = 2
#: 落单星号的最小长度:单个星号可能只是列表项符号,不算落单。
STRAY_MIN_LEN = 2

#: 中文破折号:两个 U+2014。
DASH = re.compile(r"——")
#: 紧跟中文字符的半角逗号,即"中文标点混用"里可机械判定的那一部分。
HALF_COMMA = re.compile(r"[\u4e00-\u9fff],")

#: 报告表头,与 :func:`render` 的每行格式一一对应。
HEADER = (
    "文件 | 正文字数 | 加粗 | 加粗/千字 | 破折号 | 破折号/千字 | "
    "半角逗号 | 落单星号 | 围栏 | 结论"
)


def per_1k(count: int, chars: int) -> float:
    """把计数换算成"每千正文字"的密度,保留一位小数。

    Args:
        count: 该项出现次数。
        chars: 正文字数。

    Returns:
        float: 密度;正文字数为 0(空文件、纯代码文件)时记 0.0,避免除零。
    """
    if chars == 0:
        return 0.0
    return round(count * 1000 / chars, 1)


def fence_line_count(text: str) -> int:
    """数原文里以 ``` 开头的行数(允许前导空白)。

    Args:
        text: 文件原文。

    Returns:
        int: 行数;偶数表示围栏配对,奇数表示有一处围栏没关上。

    说明:
        只数原文行首,不在正文上数 —— 围栏本身在剔除代码区时已被整块删掉,
        在正文上数不出配对关系;前导空白不算行首,带缩进的围栏同样计数。
    """
    return sum(1 for line in text.splitlines() if line.lstrip().startswith("```"))


def strip_bold(prose: str) -> tuple[str, list[int]]:
    """从正文里删掉成对的加粗跨度,并给出"删除后下标 → 正文下标"的映射。

    结果等价于 ``BOLD.sub("", prose)``,额外保留映射表,便于把落单星号定位回原文。

    Args:
        prose: 正文(已剔除代码区)。

    Returns:
        tuple[str, list[int]]: 删除加粗跨度后的文本;映射表,``映射[i]`` 为删除后
        第 ``i`` 个字符在 ``prose`` 中的下标。
    """
    out: list[str] = []
    index: list[int] = []
    cursor = 0
    for match in BOLD.finditer(prose):
        for position in range(cursor, match.start()):
            out.append(prose[position])
            index.append(position)
        cursor = match.end()
    for position in range(cursor, len(prose)):
        out.append(prose[position])
        index.append(position)
    return "".join(out), index


def stray_star_count(text: str) -> int:
    """数正文里的落单星号串(长度 >= :data:`STRAY_MIN_LEN`)。

    判定步骤:先剔除代码区取正文,再删掉成对的加粗跨度;剩下的星号串里,长度不足
    :data:`STRAY_MIN_LEN` 的单个星号不算,整行只有星号的分隔线按
    :data:`tools.md_common.RULE` 排除 —— 排除用的是**原文行**(先去掉行首行尾空白
    再比对,故带缩进的星号行也算分隔线),不是剔除代码后的行。

    Args:
        text: 文件原文。

    Returns:
        int: 落单星号串的个数。

    复杂度:
        时间 O(n),n 为文档字符数;空间 O(n)(两份下标映射)。
    """
    prose, to_source = prose_index(text)
    stripped, to_prose = strip_bold(prose)
    count = 0
    for match in STAR_RUN.finditer(stripped):
        if match.end() - match.start() < STRAY_MIN_LEN:
            continue
        line = line_at(text, to_source[to_prose[match.start()]]).strip()
        if RULE.fullmatch(line):
            continue
        count += 1
    return count


def measure(path: str | Path) -> dict:
    """算出单个 Markdown 文件的全部指标与不合格原因。

    Args:
        path: 待测的 ``.md`` 文件路径(UTF-8 读取)。

    Returns:
        dict: 键 ``path``(绝对路径)/ ``chars`` / ``bold`` / ``bold_per_1k`` /
        ``dash`` / ``dash_per_1k`` / ``half_comma`` / ``stray`` / ``fence`` /
        ``paired`` / ``reasons``(不合格原因列表)/ ``ok``(是否合格)。

    复杂度:
        时间 O(n),n 为文件字符数;空间 O(n)。

    Raises:
        OSError: 文件不存在或读不出来。
    """
    target = Path(path)
    text = target.read_text(encoding="utf-8")

    chars = prose_chars(text)
    bold = bold_count(text)
    bold_per_1k = per_1k(bold, chars)

    prose = prose_of(text)
    dash = len(DASH.findall(prose))
    dash_per_1k = per_1k(dash, chars)
    half_comma = len(HALF_COMMA.findall(prose))

    stray = stray_star_count(text)
    fence = fence_line_count(text)
    paired = fence % 2 == 0

    reasons: list[str] = []
    if bold_per_1k > MAX_BOLD_PER_1000:
        reasons.append(f"加粗 {bold_per_1k:.1f}/千字 > {MAX_BOLD_PER_1000}")
    if dash_per_1k > MAX_DASH_PER_1000:
        reasons.append(f"破折号 {dash_per_1k:.1f}/千字 > {MAX_DASH_PER_1000}")
    if half_comma > 0:
        reasons.append(f"半角逗号 {half_comma} 处")
    if stray > 0:
        reasons.append(f"落单星号 {stray} 处")
    if not paired:
        reasons.append(f"围栏不配对({fence} 行)")

    return {
        "path": target.resolve(),
        "chars": chars,
        "bold": bold,
        "bold_per_1k": bold_per_1k,
        "dash": dash,
        "dash_per_1k": dash_per_1k,
        "half_comma": half_comma,
        "stray": stray,
        "fence": fence,
        "paired": paired,
        "reasons": reasons,
        "ok": not reasons,
    }


def display_name(path: Path, root: Path) -> str:
    """给出报告里显示的文件名:在仓库内显示相对路径,否则原样显示。

    Args:
        path: 文件绝对路径。
        root: 仓库根。

    Returns:
        str: 相对 ``root`` 的路径;不在 ``root`` 下时返回原路径。
    """
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def render(rows: list[dict], root: Path) -> str:
    """把逐份指标渲染成报告文本(表头 + 每份一行 + 汇总行)。

    Args:
        rows: :func:`measure` 的结果列表。
        root: 仓库根,用于把路径显示成相对路径。

    Returns:
        str: 多行报告,末尾无空行。
    """
    lines = [HEADER]
    for row in rows:
        verdict = "OK" if row["ok"] else "不合格:" + "、".join(row["reasons"])
        fence = "配对" if row["paired"] else "不配对"
        lines.append(
            f"{display_name(row['path'], root)} | {row['chars']} | {row['bold']} | "
            f"{row['bold_per_1k']:.1f} | {row['dash']} | {row['dash_per_1k']:.1f} | "
            f"{row['half_comma']} | {row['stray']} | {fence} | {verdict}"
        )
    failed = sum(1 for row in rows if not row["ok"])
    lines.append(f"检查 {len(rows)} 份,不合格 {failed} 份")
    return "\n".join(lines)


def collect_markdown(targets: list[str], root: Path) -> list[Path]:
    """把命令行给的路径展开成待检查的 ``.md`` 文件列表。

    Args:
        targets: 文件或目录(目录递归找 ``*.md``);为空时用默认目标
            ``root/docs`` 与 ``root/README.md``。
        root: 仓库根,用于解析默认目标。

    Returns:
        list[Path]: 去重、排序后的绝对路径列表。

    Raises:
        FileNotFoundError: 某个目标路径不存在。
    """
    paths = [Path(item) for item in targets] if targets else [root / "docs", root / "README.md"]
    found: list[Path] = []
    for path in paths:
        if path.is_dir():
            found.extend(path.rglob("*.md"))
        elif path.is_file():
            found.append(path)
        else:
            raise FileNotFoundError(f"路径不存在: {path}")
    # 目录与文件混排时同一份可能被列出多次,去重后按路径排序,保证输出可复现。
    return sorted({item.resolve() for item in found})


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 只含位置参数 ``paths`` 的解析器。
    """
    parser = argparse.ArgumentParser(
        description="按《文档行文约束》统计 Markdown 的加粗与破折号密度,"
        "并检查中文标点、落单星号与围栏配对。",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="路径",
        help="要检查的 .md 文件或目录(目录递归);省略时检查仓库的 docs/ 与根 README.md。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口:统计并打印报告。

    Args:
        argv: 参数列表;``None`` 时取 ``sys.argv[1:]``。

    Returns:
        int: 全部合格 0,存在不合格文件 1。

    Raises:
        FileNotFoundError: 命令行给的路径不存在(不包装,直接抛出)。
    """
    args = build_parser().parse_args(argv)
    rows = [measure(path) for path in collect_markdown(args.paths, REPO_ROOT)]
    print(render(rows, REPO_ROOT))
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
