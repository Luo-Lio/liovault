"""当前代际定位与版本化索引读取。"""

from __future__ import annotations

import json
from pathlib import Path

from core.library import manifest
from core.library.layout import active_game_root, active_index_path
from core.library.manifest import GENERATIONS_DIR, INDEX_NAME
from core.library.schema import GenerationIndex


def _active_generation(library_root: Path, game_id: str):
    """读取库指针中指定游戏的当前代际摘要。

    Args:
        library_root: 库根目录。
        game_id: 游戏 id。

    Returns:
        ManifestGame | None: 当前游戏摘要；空库或没有该游戏时为 ``None``。

    复杂度:
        时间 O(manifest 大小)，空间 O(manifest 大小)。
    """
    current = manifest.read_manifest(library_root)
    if current is None:
        return None
    return next((item for item in current.games if item.id == game_id), None)


def _load_generation_index(library_root: Path, game: str, generation: str) -> GenerationIndex:
    """从活树版本化索引或兼容的旧代际目录读取索引。

    Args:
        library_root: 库根目录。
        game: 游戏 id。
        generation: 代际 id。

    Returns:
        GenerationIndex: 磁盘索引反序列化对象。

    复杂度:
        时间/空间 O(index 大小)。
    """
    current = manifest.read_manifest(library_root)
    active = next((item for item in (current.games if current else []) if item.id == game), None)
    if active is not None and active.generation == generation:
        path = active_index_path(library_root, game, manifest=current)
    elif active is not None:
        active_root = active_game_root(library_root, game, manifest=current)
        flat_index = active_root / "index" / f"{generation}.json"
        path = flat_index if flat_index.is_file() else (
            library_root / GENERATIONS_DIR / game / generation / INDEX_NAME
        )
    else:
        path = library_root / GENERATIONS_DIR / game / generation / INDEX_NAME
    return GenerationIndex.from_dict(json.loads(path.read_text(encoding="utf-8")))
