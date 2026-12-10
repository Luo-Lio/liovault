"""增量观看清单：按需下载条目的读写、合并与代际跟随。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from collector.pipeline.io import (
    _assemble_entries,
    _ensure_unique_keys,
    _refresh_kinds,
)
from collector.pipeline.model import _supports_keyword
from collector.unity import ExportResult
from core.fsutil import atomic_write_json
from core.library.layout import active_game_root
from core.library.schema import GenerationIndex, IndexEntry, LibraryFile
from core.library.writer import GenerationWriter


def _view_overlay_path(library_root: str | Path, game_id: str) -> Path:
    """返回按需下载使用的增量观看清单路径。

    清单放在活动游戏树的 ``derived/view/overlay.json``,与稳定派生 URL
    ``/lib/derived/<game>/view/overlay.json`` 对应,不写库根或代际目录。
    """
    return active_game_root(library_root, game_id) / "derived" / "view" / "overlay.json"


def _read_view_overlay_document(
    path: Path, game_id: str, generation: str
) -> dict[str, Any] | None:
    """读取同代际的增量观看清单原文;身份不符或损坏时返回 ``None``。"""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if (
        not isinstance(document, dict)
        or document.get("schema") != 1
        or document.get("game") != game_id
        or document.get("generation") != generation
        or not isinstance(document.get("entries"), list)
    ):
        return None
    return document


def _read_view_overlay(path: Path, game_id: str, generation: str) -> dict[str, dict[str, Any]]:
    """读取同代际的增量观看清单,返回 key 到条目的映射。

    路径不存在、JSON 损坏、游戏或代际不符时返回空映射,不把旧代际的增量
    条目混进当前库。
    """
    document = _read_view_overlay_document(path, game_id, generation)
    if document is None:
        return {}
    entries: dict[str, dict[str, Any]] = {}
    for row in document["entries"]:
        if isinstance(row, dict) and isinstance(row.get("key"), str) and row["key"]:
            entries[row["key"]] = row
    return entries


def _overlay_entry(row: Any) -> IndexEntry | None:
    """把增量清单的一行还原成参与派生的轻量索引条目。

    清单里的文件只保留路径与角色,没有字节数和摘要;还原时把 ``bytes`` 记为
    0、摘要留空,让插件按「未知」处理,而不是拿 0 去做完整性校验。条目来自
    本程序自己写出的清单,``complete`` 可以按已导出处理。
    """
    if not isinstance(row, Mapping):
        return None
    key = row.get("key")
    if not isinstance(key, str) or not key:
        return None
    files: list[LibraryFile] = []
    for item in row.get("files") or []:
        if not isinstance(item, Mapping):
            continue
        path = item.get("path")
        if not isinstance(path, str) or not path:
            continue
        files.append(LibraryFile(path, str(item.get("role") or ""), 0, ""))
    return IndexEntry(
        key=key,
        kind=str(row.get("kind") or "other"),
        group=str(row.get("group") or ""),
        tags=[str(tag) for tag in (row.get("tags") or []) if isinstance(tag, str) and tag],
        files=files,
        source_bundles=[],
        depends_on=[],
        complete=True,
        ext={},
    )


def _overlay_candidate_entries(
    previous_index: GenerationIndex,
    previous_rows: list[Any],
    additions: list[IndexEntry],
) -> list[IndexEntry]:
    """合并基础索引、已有增量条目与本次条目,供模块编译增量产物。

    同一 key 以本次条目为准,但保留旧条目里路径不同的文件;清单里已有的
    素材与脚本要继续参与本轮派生,否则再次下载时会误报缺件。
    """
    by_key = {entry.key: entry for entry in previous_index.entries}
    for row in previous_rows:
        entry = _overlay_entry(row)
        if entry is not None:
            by_key[entry.key] = entry
    for entry in additions:
        previous = by_key.get(entry.key)
        if previous is not None:
            paths = {file.path for file in entry.files}
            entry.files = [
                *entry.files,
                *(file for file in previous.files if file.path not in paths),
            ]
        by_key[entry.key] = entry
    return sorted(by_key.values(), key=lambda item: item.key)


def _write_view_overlay(
    library_root: str | Path,
    game_id: str,
    generation: str,
    additions: list[IndexEntry],
    *,
    catalog: Mapping[str, Any] | None = None,
) -> Path:
    """把本次导出的条目合并进增量观看清单并原子落盘。

    清单只保存观看层需要的精简字段;同 key 的新条目覆盖旧条目。``catalog``
    是模块给出的目录补丁,原样存档供观看层叠加;省略时保留原补丁。返回写入
    路径,供调用方记录或测试断言。
    """
    from core.library.view_index import slim_entry

    path = _view_overlay_path(library_root, game_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = _read_view_overlay_document(path, game_id, generation)
    entries = _read_view_overlay(path, game_id, generation)
    for entry in additions:
        slim = slim_entry(entry)
        previous = entries.get(slim["key"])
        if isinstance(previous, dict):
            # 同一素材多次下载可能只产出部分角色；按文件路径合并，别把已下载
            # 的其它角色覆盖掉。
            merged: list[dict[str, Any]] = []
            seen: set[str] = set()
            for file in [*(previous.get("files") or []), *slim["files"]]:
                if not isinstance(file, dict):
                    continue
                path_value = str(file.get("path") or "")
                if not path_value or path_value in seen:
                    continue
                seen.add(path_value)
                merged.append({"role": str(file.get("role") or ""), "path": path_value})
            slim["files"] = merged
        entries[slim["key"]] = slim
    payload_document: dict[str, Any] = {
        "schema": 1,
        "game": game_id,
        "generation": generation,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entries": [entries[key] for key in sorted(entries)],
    }
    if catalog is not None:
        payload_document["catalog"] = dict(catalog)
    elif document is not None and isinstance(document.get("catalog"), Mapping):
        payload_document["catalog"] = document["catalog"]
    atomic_write_json(path, payload_document, indent=None)
    return path


def publish_overlay_patch(
    library_root: str | Path,
    game_id: str,
    previous_index: GenerationIndex,
    selected: list[dict[str, Any]],
    to_export: list[dict[str, Any]],
    exports: ExportResult,
    writer: GenerationWriter,
    prewritten_files: dict[tuple[str, str], list[LibraryFile]],
    module: Any,
) -> int:
    """把本次导出的条目写成增量观看清单，返回写入条数。

    只编译本次选中章节的剧情程序，并作为增量条目一起发布；整库索引与派生
    文档不重建。没有可写条目时保持原清单不动。模块可选实现
    ``build_overlay_artifacts``：返回本次要落盘的文件与观看层目录补丁，供
    目录驱动的观看层在启动时叠加。
    """
    patch_entries = _assemble_entries(
        to_export, exports, writer, [],
        prewritten_files=prewritten_files,
    )
    patch_entries = _refresh_kinds(patch_entries, module.classify)
    _ensure_unique_keys(patch_entries)
    overlay_path = _view_overlay_path(library_root, game_id)
    document = _read_view_overlay_document(
        overlay_path, game_id, previous_index.generation
    )
    previous_rows = list(document["entries"]) if document is not None else []
    previous_catalog = document.get("catalog") if document is not None else None
    overlay_catalog: Mapping[str, Any] | None = None
    build_overlay_artifacts = getattr(module, "build_overlay_artifacts", None)
    story_groups = {
        str(item.get("group") or "")
        for item in selected
        if str(item.get("kind") or "") == "story"
        and str(item.get("group") or "")
    }
    if callable(build_overlay_artifacts):
        # 目录驱动的游戏（DOTABYSS）需要同时更新剧情程序与目录行；模块在
        # 基础索引之外看到已有增量条目，避免再次下载时把旧素材当成缺件。
        story_keys = sorted({
            str(item.get("key") or "")
            for item in selected
            if str(item.get("kind") or "") == "story" and item.get("key")
        })
        candidate_index = GenerationIndex(
            previous_index.schema,
            game_id,
            previous_index.generation,
            previous_index.source,
            _overlay_candidate_entries(previous_index, previous_rows, patch_entries),
        )
        artifact_kwargs: dict[str, Any] = {"previous_index": previous_index}
        if _supports_keyword(build_overlay_artifacts, "chapters"):
            artifact_kwargs["chapters"] = story_keys
        if _supports_keyword(build_overlay_artifacts, "previous_catalog"):
            artifact_kwargs["previous_catalog"] = previous_catalog
        artifacts = build_overlay_artifacts(
            candidate_index, writer.staging_dir, **artifact_kwargs
        )
        if not isinstance(artifacts, Mapping):
            raise ValueError("overlay artifact hook 必须返回映射")
        files = artifacts.get("files") or {}
        if not isinstance(files, Mapping):
            raise ValueError("overlay artifact files 必须是路径到产物的映射")
        for relative, metadata in sorted(files.items(), key=lambda item: str(item[0])):
            if not isinstance(relative, str) or not relative:
                raise ValueError(f"overlay artifact 路径无效: {relative!r}")
            if not isinstance(metadata, Mapping):
                raise ValueError(f"overlay artifact 条目无效: {relative!r}")
            payload = metadata.get("data")
            if not isinstance(payload, bytes) or not payload:
                raise ValueError(f"overlay artifact 内容无效: {relative!r}")
            tags = metadata.get("tags", ["story-program"])
            if not isinstance(tags, list) or any(
                not isinstance(tag, str) or not tag for tag in tags
            ):
                raise ValueError(f"overlay artifact 标签无效: {relative!r}")
            ext = metadata.get("ext", {})
            if not isinstance(ext, Mapping):
                raise ValueError(f"overlay artifact 扩展无效: {relative!r}")
            replace_existing = metadata.get("replace", False)
            if not isinstance(replace_existing, bool):
                raise ValueError(f"overlay artifact replace 无效: {relative!r}")
            file = writer.add_raw(
                relative,
                payload,
                str(metadata.get("role") or "text"),
                replace=replace_existing,
            )
            patch_entries.append(IndexEntry(
                key=relative,
                kind=str(metadata.get("kind") or "other"),
                group=str(metadata.get("group") or "story"),
                tags=list(tags),
                files=[file],
                source_bundles=[],
                depends_on=[],
                complete=True,
                ext=dict(ext),
            ))
        catalog_patch = artifacts.get("catalog")
        if catalog_patch is not None:
            if not isinstance(catalog_patch, Mapping):
                raise ValueError("overlay artifact catalog 必须是映射")
            overlay_catalog = dict(catalog_patch)
    elif callable(getattr(module, "build_generation_artifacts", None)) and story_groups:
        build_generation_artifacts = module.build_generation_artifacts
        # 章节包刚下载时，剧情程序还没在基础索引里生成；这里只编译本次
        # 选中章节，并把程序作为增量条目一起发布。
        candidate_index = GenerationIndex(
            previous_index.schema,
            game_id,
            previous_index.generation,
            previous_index.source,
            patch_entries,
        )
        artifact_kwargs = {}
        if _supports_keyword(build_generation_artifacts, "chapters"):
            artifact_kwargs["chapters"] = sorted(story_groups)
        artifacts = build_generation_artifacts(
            candidate_index, writer.staging_dir,
            previous_index=previous_index, **artifact_kwargs,
        )
        if not isinstance(artifacts, Mapping):
            raise ValueError("generation artifact hook 必须返回路径到产物的映射")
        for relative, metadata in sorted(artifacts.items(), key=lambda item: str(item[0])):
            if not isinstance(relative, str) or not relative.startswith("story/"):
                continue
            if relative == "story/catalog.json" or not relative.endswith(".json"):
                continue
            chapter = relative[len("story/"):-len(".json")]
            if chapter not in story_groups or not isinstance(metadata, Mapping):
                continue
            payload = metadata.get("data")
            if not isinstance(payload, bytes) or not payload:
                raise ValueError(f"剧情程序内容无效: {relative!r}")
            file = writer.add_raw(relative, payload, "text")
            patch_entries.append(IndexEntry(
                key=relative,
                kind="other",
                group="story",
                tags=["story-program"],
                files=[file],
                source_bundles=[],
                depends_on=[],
                complete=True,
                ext={"chapter": chapter},
            ))
    if patch_entries or overlay_catalog is not None:
        _write_view_overlay(
            library_root, game_id, previous_index.generation, patch_entries,
            catalog=overlay_catalog,
        )
    return len(patch_entries)


def _retarget_view_overlay(
    library_root: str | Path, game_id: str, old_generation: str, new_generation: str
) -> None:
    """把增量观看清单的代际号跟到刚发布的新代际。

    普通增量任务(例如单独下语音)也会发布新索引;增量条目本身仍有效,只需
    改代际号,观看层才不会因为代际不符整份丢弃。清单不存在或代际不符时不动。
    """
    path = _view_overlay_path(library_root, game_id)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if (
        not isinstance(document, dict)
        or document.get("schema") != 1
        or document.get("game") != game_id
        or document.get("generation") != old_generation
        or not isinstance(document.get("entries"), list)
    ):
        return
    document["generation"] = new_generation
    document["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    atomic_write_json(path, document, indent=None)
