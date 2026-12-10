"""共用时间工具。"""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> str:
    """返回秒精度、以 ``Z`` 结尾的 UTC 时间戳。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
