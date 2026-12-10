"""构建经过脱敏的诊断文档与内存 zip。"""

from __future__ import annotations

import ipaddress
import json
import os
import platform
import re
import sys
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from core.library.manifest import read_manifest

__all__ = ["build_diagnostics", "build_diagnostics_zip", "sanitize_text"]

_IPV4_CANDIDATE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_BEARER = re.compile(r"(?i)(\bauthorization\s*:\s*bearer\s+)[^\s,;]+")
_ASSIGNMENT = re.compile(r"(?i)(\b(?:token|api_key|password|secret)\s*=\s*)([^\s&;,]+)")


def _path_regex(path: str | os.PathLike[str]) -> re.Pattern[str] | None:
    """构造同时匹配正反斜杠路径分隔符的大小写无关正则。

    Args:
        path: 要匹配的文件系统路径。

    Returns:
        re.Pattern[str] | None: 正则表达式；空路径返回 ``None``。

    复杂度:
        时间/空间 O(路径长度)。
    """
    value = os.path.expanduser(os.fspath(path)).strip()
    if not value:
        return None
    pieces = re.split(r"[\\/]", value)
    expression = r"[\\/]".join(re.escape(piece) for piece in pieces)
    return re.compile(expression, re.IGNORECASE)


def sanitize_text(
    text: str,
    *,
    library_root: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> str:
    """将主目录、库根、非回环 IPv4 与常见凭据写法替换为占位符。

    Args:
        text: 待脱敏文本。
        library_root: 可选资源库根路径。
        home: 可选用户主目录；缺省取 ``Path.home()``。

    Returns:
        str: 替换敏感路径、地址与凭据后的文本。

    复杂度:
        时间 O(文本长度),空间 O(文本长度)。
    """
    result = str(text)
    if library_root is not None:
        pattern = _path_regex(library_root)
        if pattern is not None:
            result = pattern.sub("<library>", result)
    home_path = home if home is not None else Path.home()
    pattern = _path_regex(home_path)
    if pattern is not None:
        result = pattern.sub("%USERPROFILE%", result)

    def redact_ip(match: re.Match[str]) -> str:
        """只替换可解析的非回环 IPv4 地址。"""
        candidate = match.group(0)
        try:
            address = ipaddress.IPv4Address(candidate)
        except ipaddress.AddressValueError:
            return candidate
        return candidate if address.is_loopback else "<lan-ip>"

    result = _IPV4_CANDIDATE.sub(redact_ip, result)
    result = _BEARER.sub(r"\1[redacted]", result)
    result = _ASSIGNMENT.sub(r"\1[redacted]", result)
    return result


def _timestamp(now: datetime | str | None) -> str:
    """归一化诊断生成时间为秒精度 UTC ISO 字符串。

    Args:
        now: 可选 datetime 或已格式化的时间字符串。

    Returns:
        str: UTC 时间戳，形如 ``2026-11-10T00:00:00Z``。
    """
    if isinstance(now, str):
        return now
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sanitize_value(value: Any, library_root, home) -> Any:
    """递归脱敏 JSON 兼容结构中的所有文本值。

    Args:
        value: 要遍历的标量、映射或序列。
        library_root: 要隐藏的资源库根路径。
        home: 要隐藏的用户主目录。

    Returns:
        Any: 形状不变且文本值已脱敏的数据。

    复杂度:
        时间/空间 O(输入结构大小)。
    """
    if isinstance(value, str):
        return sanitize_text(value, library_root=library_root, home=home)
    if isinstance(value, dict):
        return {str(key): _sanitize_value(item, library_root, home) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, library_root, home) for item in value]
    return value


def _task_wire(task: Any) -> dict[str, Any]:
    """从线上字典或 TaskRecord 提取诊断要求的六个任务字段。

    Args:
        task: 线上字典、带 ``to_wire`` 的任务记录或其它值。

    Returns:
        dict[str, Any]: 只含诊断所需字段的任务快照。

    复杂度:
        时间/空间 O(1),不计对象序列化成本。
    """
    if hasattr(task, "to_wire"):
        task = task.to_wire()
    if not isinstance(task, dict):
        return {}
    return {
        "id": task.get("id"),
        "game": task.get("game"),
        "state": task.get("state"),
        "error": task.get("error"),
        "started_at": task.get("started_at", task.get("startedAt")),
        "ended_at": task.get("ended_at", task.get("endedAt")),
    }


def build_diagnostics(
    library_root,
    *,
    settings=None,
    task_history=None,
    log_lines=None,
    now=None,
) -> dict:
    """汇总脱敏后的运行环境、库摘要、最近任务与最近日志。

    Args:
        library_root: 资源库根目录。
        settings: 可选 ``Settings`` 实例或可 JSON 序列化映射。
        task_history: 可选任务历史序列或迭代器。
        log_lines: 可选日志行序列。
        now: 可选生成时间，便于调用方测试固定输出。

    Returns:
        dict: 符合诊断 schema 的脱敏文档。

    复杂度:
        时间/空间 O(任务历史 + 日志 + 清单大小)。
    """
    root = Path(library_root)
    generated_at = _timestamp(now)
    settings_doc = settings.to_dict() if hasattr(settings, "to_dict") else settings
    if settings_doc is None:
        settings_doc = {}
    try:
        manifest = read_manifest(root)
    except (OSError, ValueError, TypeError):
        manifest = None
    if manifest is None:
        library_doc: dict[str, Any] = {"schema": None, "toolVersion": "0.0.1", "games": []}
    else:
        library_doc = {
            "schema": manifest.schema,
            "toolVersion": manifest.tool_version,
            "games": [
                {
                    "id": game.id,
                    "generation": game.generation,
                    "entryCount": game.entry_count,
                    "complete": game.complete,
                }
                for game in manifest.games
            ],
        }

    tasks = [_task_wire(task) for task in (task_history or [])]
    tasks = [_sanitize_value(task, root, None) for task in tasks[-50:]]
    logs = [sanitize_text(str(line), library_root=root) for line in (log_lines or [])[-300:]]
    try:
        home = Path.home()
    except (OSError, RuntimeError):
        home = None
    diagnostics = {
        "schema": 1,
        "generatedAt": generated_at,
        "app": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "frozen": bool(getattr(sys, "frozen", False)),
        },
        "settings": _sanitize_value(settings_doc, root, home),
        "library": library_doc,
        "tasks": tasks,
        "logs": [sanitize_text(line, library_root=root, home=home) for line in logs],
    }
    return diagnostics


def build_diagnostics_zip(
    library_root,
    *,
    settings=None,
    task_history=None,
    log_lines=None,
    now=None,
) -> bytes:
    """将诊断 JSON、脱敏日志与说明文本压入内存 zip 并返回字节。

    Args:
        library_root: 资源库根目录。
        settings: 可选设置快照。
        task_history: 可选任务历史。
        log_lines: 可选日志行。
        now: 可选生成时间。

    Returns:
        bytes: 完整 zip 内容，不在磁盘创建临时文件。

    复杂度:
        时间/空间 O(诊断文档与日志大小)。
    """
    diagnostics = build_diagnostics(
        library_root,
        settings=settings,
        task_history=task_history,
        log_lines=log_lines,
        now=now,
    )
    buffer = BytesIO()
    logs = diagnostics["logs"]
    log_text = "\n".join(logs) + ("\n" if logs else "")
    readme = (
        "LioVault 诊断包\n\n"
        "diagnostics.json 包含应用环境、资源库摘要、最近任务和日志行。\n"
        "日志内容经过脱敏；分享前请自行检查诊断数据。\n"
    )
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "diagnostics.json",
            json.dumps(diagnostics, ensure_ascii=False, indent=2) + "\n",
        )
        archive.writestr("logs/liovault.log", log_text)
        archive.writestr("README.txt", readme)
    return buffer.getvalue()
