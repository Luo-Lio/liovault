"""派生文档的路径、身份校验与暂存。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from collector.pipeline.source import _STRICT_SOURCE_MODES
from core.library.paths import normalize_relative
from core.library.schema import GenerationIndex, LibraryFile
from core.library.writer import GenerationWriter


def _validate_derived_payloads(
    payloads: Any, index: GenerationIndex, require_identity: bool
) -> dict[str, bytes]:
    """校验派生目录路径、文件字节和身份字段。

    Args:
        payloads: ``{相对路径: bytes}`` 映射。
        index: 候选 generation 索引。
        require_identity: 是否要求每份 JSON 带完整 generation/source 身份。

    Returns:
        dict[str, bytes]: 路径已规范化且身份校验通过的文件。

    Raises:
        ValueError: 类型、路径、文件或身份无效。

    复杂度:
        时间 O(总路径长度 + JSON 字节数)，空间 O(派生文件总字节数)。
    """
    if not isinstance(payloads, Mapping) or not payloads:
        raise ValueError("DOTABYSS 派生数据必须是非空路径到 bytes 映射")
    validated: dict[str, bytes] = {}
    for raw_path, raw_bytes in payloads.items():
        try:
            safe_path = normalize_relative(raw_path)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"派生文件路径不安全: {raw_path!r}") from exc
        if safe_path != raw_path:
            raise ValueError(f"派生文件路径必须使用规范 POSIX 写法: {raw_path!r}")
        if safe_path in validated:
            raise ValueError(f"派生文件路径重复: {safe_path!r}")
        if not isinstance(raw_bytes, bytes):
            raise ValueError(f"派生文件内容必须为 bytes: {safe_path!r}")
        if not raw_bytes:
            raise ValueError(f"派生文件内容为空: {safe_path!r}")
        if require_identity and safe_path.lower().endswith(".json"):
            try:
                document = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"派生 JSON 无效: {safe_path!r}") from exc
            expected_source = index.source.to_dict()
            identity = (
                isinstance(document, dict)
                and document.get("schema") == index.schema
                and document.get("game") == index.game
                and document.get("generation") == index.generation
                and document.get("source") == expected_source
                and document.get("source_mode") in _STRICT_SOURCE_MODES
            )
            if not identity:
                raise ValueError(f"派生 JSON 身份与候选 generation 不匹配: {safe_path!r}")
        validated[safe_path] = raw_bytes
    return validated


def _stage_derived(writer: GenerationWriter, payloads: dict[str, bytes]) -> list[LibraryFile]:
    """把游戏模块生成的派生文档写进 writer 的 ``.next/derived``。

    Args:
        writer: 当前活树写入事务。
        payloads: 已验证的相对路径与内容。

    Returns:
        list[LibraryFile]: 进入派生暂存的文件记录。

    复杂度:
        时间 O(派生文件总字节数)，空间 O(文件记录数)。
    """
    return [
        writer.stage_derived(f"derived/{relative}", data, "text")
        for relative, data in payloads.items()
    ]
