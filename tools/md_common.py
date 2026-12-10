"""Markdown 正文口径的公共实现:剔除代码区、数正文字数、定位加粗跨度。

口径来自全局 ``AGENTS.md`` 的《文档行文约束》:**统计加粗与破折号前,先剔除
围栏代码块与行内代码**。``md_style_lint.py``(密度统计)与
``md_preserve_check.py``(保全校验)共用本模块,两把尺子的口径在此定义一次。

术语:

- **代码区**:围栏代码块(````` ``` ````` 起止)与行内代码(`` ` `` 包裹,不跨行);
- **正文**:原文剔除全部代码区后按原顺序拼接得到的文本;
- **正文字数**:正文里非空白字符的个数(即密度分母,单位为"千字")。
"""

from __future__ import annotations

import re

#: 围栏代码块:从 ``` 到下一个 ```,``re.S`` 使 ``.`` 跨行。
FENCE = re.compile(r"```.*?```", re.S)
#: 行内代码:`` `...` ``,内容不含反引号与换行,故不跨行、也不会吃掉围栏。
INLINE = re.compile(r"`[^`\n]*`")
#: 加粗跨度:正文里成对的 ``**``;跨度内不含星号与换行(嵌套加粗不存在)。
BOLD = re.compile(r"\*\*(?P<body>[^*\n]+?)\*\*")
#: 连续星号串。长度 >= 2 且不属于任何加粗跨度者,即"落单标记"(见 md_style_lint)。
STAR_RUN = re.compile(r"\*+")
#: 整行只有星号(3 个及以上)是 Markdown 分隔线,不是标记错误。
RULE = re.compile(r"^\*+$")


def code_spans(text: str) -> list[tuple[int, int]]:
    """列出需要整体保留的代码区区间,并合并重叠部分。

    Args:
        text: 文件原文。

    Returns:
        list[tuple[int, int]]: 按起点升序、互不重叠的 ``(起点, 终点)`` 区间。

    复杂度:
        时间 O(匹配数 × log 匹配数);空间 O(匹配数)。
    """
    spans = [m.span() for m in FENCE.finditer(text)] + [m.span() for m in INLINE.finditer(text)]
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def prose_index(text: str) -> tuple[str, list[int]]:
    """取正文,并给出"正文下标 → 原文下标"的映射。

    Args:
        text: 文件原文。

    Returns:
        tuple[str, list[int]]: 正文;以及映射表,``映射[i]`` 为正文第 ``i`` 个
        字符在原文中的下标。调用方据此可把正文里的位置换算回原文位置
        (例如删除某个星号)。
    """
    out: list[str] = []
    index: list[int] = []
    cursor = 0
    for start, end in code_spans(text):
        out.append(text[cursor:start])
        index.extend(range(cursor, start))
        cursor = end
    out.append(text[cursor:])
    index.extend(range(cursor, len(text)))
    return "".join(out), index


def prose_of(text: str) -> str:
    """取正文(原文剔除代码区后拼接)。

    Args:
        text: 文件原文。

    Returns:
        str: 正文。
    """
    return prose_index(text)[0]


def prose_chars(text: str) -> int:
    """数正文字数(非空白字符个数)。

    Args:
        text: 文件原文。

    Returns:
        int: 正文字数,即密度指标的分母。
    """
    return len(re.sub(r"\s", "", prose_of(text)))


def bold_count(text: str) -> int:
    """数正文里的加粗跨度个数。

    Args:
        text: 文件原文。

    Returns:
        int: ``**...**`` 的对数。
    """
    return len(BOLD.findall(prose_of(text)))


def code_bits(text: str) -> list[str]:
    """按出现顺序取出全部代码片段(围栏块与行内代码),供保全校验比对。

    Args:
        text: 文件原文。

    Returns:
        list[str]: 代码片段原文列表,顺序按片段起点;围栏内的行内代码会
        再出现一次,对"是否被改动"的判定无影响。
    """
    matches = sorted(list(FENCE.finditer(text)) + list(INLINE.finditer(text)), key=lambda m: m.start())
    return [m.group(0) for m in matches]


def line_at(text: str, position: int) -> str:
    """取 ``position`` 所在的整行。

    Args:
        text: 文本。
        position: 字符下标。

    Returns:
        str: 该行内容(不含换行符);``position`` 越界时按最近一端处理。
    """
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    return text[start : len(text) if end < 0 else end]
