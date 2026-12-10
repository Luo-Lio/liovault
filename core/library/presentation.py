"""面向用户输出库错误时移除内部版本编号与物理目录。"""

from __future__ import annotations

import re
from collections.abc import Iterable

#: 失败摘要默认最多展示的条数。
FAILURE_PREVIEW_COUNT = 8

#: 失败摘要里单条最多保留的字符数。
FAILURE_PREVIEW_CHARS = 300

_VERSION_TOKEN = re.compile(r"(?i)\bg\d+\b")
_INTERNAL_VERSION_PATH = re.compile(
    r"(?i)(?:[A-Za-z]:[\\/])?(?:[^\\/\s,;:()]+[\\/])*?"
    r"(?:generations|derived)[\\/][^\\/\s,;:()]+[\\/]+g\d+"
    r"(?:[\\/][^\\/\s,;:()]*)*"
)


def user_safe_text(value: str | None) -> str:
    """隐藏错误和进度文案中的内部版本号及版本目录路径。

    Args:
        value: 原始文本；空值按空字符串处理。

    Returns:
        str: 可显示给用户的文本。

    复杂度:
        时间 O(n)，空间 O(n)，n 为输入文本长度。
    """
    if not isinstance(value, str) or not value:
        return ""
    text = _INTERNAL_VERSION_PATH.sub("当前游戏资料", value)
    return _VERSION_TOKEN.sub("当前版本", text)


def summarize_failures(
    failures: Iterable[str],
    *,
    limit: int = FAILURE_PREVIEW_COUNT,
    item_chars: int = FAILURE_PREVIEW_CHARS,
) -> str:
    """把可能很长的校验失败清单压成一条有上限的摘要。

    完整清单仍保留在 :class:`VerifyReport` 里；这里只负责异常与命令行输出，
    避免一个缺文件的代际把几十 MB 文本写进 stderr。

    Args:
        failures: 逐条失败说明。
        limit: 最多展示的条数；必须是正整数。
        item_chars: 单条最多保留的字符数；必须是正整数。

    Returns:
        str: 前 ``limit`` 条以 ``; `` 连接；有截断时附剩余条数与总数。
        清单为空时返回「未知错误」。

    Raises:
        ValueError: ``limit`` 或 ``item_chars`` 不是正整数。
        TypeError: 参与展示的失败项不是字符串。

    复杂度:
        时间 O(min(N, limit) * item_chars)，空间同阶；N 为失败条数。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit 必须是正整数")
    if isinstance(item_chars, bool) or not isinstance(item_chars, int) or item_chars < 1:
        raise ValueError("item_chars 必须是正整数")
    items = list(failures)
    if not items:
        return "未知错误"
    shown: list[str] = []
    for item in items[:limit]:
        if not isinstance(item, str):
            raise TypeError("failures 的每一项都必须是字符串")
        shown.append(item if len(item) <= item_chars else item[:item_chars] + "…")
    text = "; ".join(shown)
    if len(items) > limit:
        text += f"; …另有 {len(items) - limit} 条(共 {len(items)} 条)"
    return text
