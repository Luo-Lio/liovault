"""保留 UTF-8 字节格式的 JSON 序列化工具。"""

from __future__ import annotations

import json
from typing import Any


def json_bytes(
    value: Any,
    *,
    indent: int | None = None,
    compact: bool = False,
    newline: bool = False,
    ensure_ascii: bool = False,
) -> bytes:
    """按给定格式序列化为 UTF-8 字节。"""
    separators = (",", ":") if compact else None
    text = json.dumps(
        value,
        ensure_ascii=ensure_ascii,
        indent=indent,
        separators=separators,
    )
    if newline:
        text += "\n"
    return text.encode("utf-8")


def compact_json_bytes(value: Any, *, newline: bool = True) -> bytes:
    """使用紧凑分隔符序列化 UTF-8 JSON。"""
    return json_bytes(value, compact=True, newline=newline)


def indented_json_bytes(value: Any) -> bytes:
    """使用两格缩进并以换行结尾序列化 UTF-8 JSON。"""
    return json_bytes(value, indent=2, newline=True)


def default_json_bytes(value: Any) -> bytes:
    """使用默认分隔符并以换行结尾序列化 UTF-8 JSON。"""
    return json_bytes(value, newline=True)
