"""修复活树派生 JSON 的游戏、代际与来源身份。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from collector.pipeline.errors import Cancelled
from collector.pipeline.progress import _notify
from core.fsutil import atomic_write_bytes
from core.library.layout import active_game_root, active_index_path
from core.library.locks import game_collection_lock
from core.library.manifest import read_manifest
from core.library.schema import SCHEMA, GenerationIndex
from tools.import_common import SOURCE_MODES, reidentify_derived

LOGGER = logging.getLogger(__name__)
_CANCEL_CHECK_INTERVAL = 32


def _check_cancelled(should_cancel: Any | None) -> None:
    if should_cancel is not None and should_cancel():
        raise Cancelled("用户取消派生文档身份修复")


def _active_generation(library_root: Path, game: str):
    current = read_manifest(library_root)
    row = next(
        (item for item in (current.games if current else []) if item.id == game),
        None,
    )
    if row is None or not row.generation:
        raise ValueError(f"资源库没有已激活的游戏代际: {game}")

    index_path = active_index_path(library_root, game, manifest=current)
    document = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"活动索引必须是 JSON 对象: {index_path}")
    index = GenerationIndex.from_dict(document)
    if (index.schema, index.game, index.generation) != (SCHEMA, game, row.generation):
        raise ValueError("活动索引身份与 manifest 不一致，拒绝修复派生文档")
    return row.generation, index.source, active_game_root(
        library_root, game, manifest=current
    )


def _derived_json_files(derived_root: Path) -> list[Path]:
    """枚举普通 JSON 文件，跳过任意层级的符号链接。"""
    if derived_root.is_symlink() or not derived_root.exists():
        return []
    if not derived_root.is_dir():
        raise ValueError(f"派生路径不是目录: {derived_root}")

    paths: list[Path] = []
    pending = [derived_root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
        for entry in ordered:
            if entry.is_symlink():
                continue
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                pending.append(path)
            elif entry.is_file(follow_symlinks=False) and path.suffix.lower() == ".json":
                paths.append(path)
    return sorted(paths, key=lambda path: path.relative_to(derived_root).as_posix())


def _needs_reidentification(
    document: dict[str, Any], game: str, generation: str, source: dict[str, str]
) -> bool:
    if (
        document.get("game") != game
        or document.get("generation") != generation
        or document.get("source") != source
    ):
        return True
    if (
        "source_asset_version" in document
        and document["source_asset_version"] != source["asset_version"]
    ):
        return True
    source_mode = document.get("source_mode")
    return "source_mode" in document and (
        not isinstance(source_mode, str) or source_mode not in SOURCE_MODES
    )


def repair_derived_identity(
    library_root: str | Path,
    game: str,
    *,
    on_progress=None,
    should_cancel=None,
) -> str:
    """把派生 JSON 的身份字段修复为当前活动索引身份并返回其代际。"""
    root = Path(library_root)
    with game_collection_lock(root, game):
        _check_cancelled(should_cancel)
        generation, source_ref, game_root = _active_generation(root, game)
        source = source_ref.to_dict()
        derived_root = game_root / "derived"
        files = _derived_json_files(derived_root)
        _notify(on_progress, "select", 1, 1, f"已找到 {len(files)} 个派生 JSON")

        repaired = 0
        parse_failures = 0
        for position, path in enumerate(files, 1):
            if position > 1 and (position - 1) % _CANCEL_CHECK_INTERVAL == 0:
                _check_cancelled(should_cancel)
            try:
                raw = path.read_bytes()
                document = json.loads(raw.decode("utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                parse_failures += 1
                LOGGER.warning("跳过无法解析的派生 JSON %s: %s", path, exc)
            else:
                if (
                    isinstance(document, dict)
                    and isinstance(document.get("source"), dict)
                    and _needs_reidentification(document, game, generation, source)
                ):
                    relative = path.relative_to(game_root).as_posix()
                    updated = reidentify_derived(
                        relative, raw, game, generation, source_ref
                    )
                    atomic_write_bytes(path, updated)
                    repaired += 1
            _notify(
                on_progress,
                "merge",
                position,
                len(files),
                f"正在检查派生文档 {path.relative_to(derived_root).as_posix()}",
            )

        _check_cancelled(should_cancel)
        summary = (
            f"修复完成:改写 {repaired} 个,跳过解析失败 {parse_failures} 个 JSON"
        )
        if files:
            _notify(on_progress, "merge", len(files), len(files), summary)
        LOGGER.info(
            "派生文档身份修复完成: game=%s generation=%s scanned=%d repaired=%d parse_failures=%d",
            game,
            generation,
            len(files),
            repaired,
            parse_failures,
        )
        return generation
