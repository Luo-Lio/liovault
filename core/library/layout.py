"""旧版与当前资源库布局之间的安全寻址。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core.library.manifest import GENERATIONS_DIR, read_manifest
from core.library.paths import normalize_relative


def _game_row(library_root: Path, game: str, manifest: Any | None):
    """从清单定位游戏条目，不把未知游戏当成空布局。"""
    if not isinstance(game, str):
        raise ValueError("游戏 ID 必须是安全的单段路径")
    safe_game = normalize_relative(game)
    if "/" in safe_game:
        raise ValueError("游戏 ID 必须是安全的单段路径")
    current = manifest if manifest is not None else read_manifest(library_root)
    row = next((item for item in (current.games if current else []) if item.id == safe_game), None)
    if row is None:
        raise FileNotFoundError(f"库清单里没有游戏: {safe_game}")
    return row


def _inside_root(root: Path, relative: str) -> Path:
    """解析库内相对路径，并拒绝符号链接将路径带出库根。"""
    safe_relative = normalize_relative(relative)
    candidate = root / Path(*safe_relative.split("/"))
    real_root = Path(os.path.realpath(root))
    real_candidate = Path(os.path.realpath(candidate))
    try:
        real_candidate.relative_to(real_root)
    except ValueError as exc:
        raise ValueError("库清单路径越出库根") from exc
    return candidate


def active_game_root(
    library_root: str | os.PathLike[str], game: str, *, manifest: Any | None = None
) -> Path:
    """返回当前游戏目录，兼容固定目录与旧代际目录两种清单路径。

    清单 `path` 是首选，支持固定游戏目录；旧清单若路径失效，则按其 generation
    回退到传统的 `generations/<game>/<generation>` 位置。

    Args:
        library_root: 资源库根目录。
        game: 单段游戏 ID。
        manifest: 可选的已解析清单，省略时从磁盘读取。

    Returns:
        Path: 当前游戏根目录。

    Raises:
        ValueError: 游戏 ID 或清单路径不安全。
        FileNotFoundError: 清单无此游戏或当前游戏目录不存在。
    """
    root = Path(library_root)
    row = _game_row(root, game, manifest)
    declared = _inside_root(root, row.path)
    if declared.is_dir():
        return declared

    generation = normalize_relative(row.generation)
    if "/" in generation:
        raise ValueError("清单中的版本标识不安全")
    fallback = _inside_root(root, f"{GENERATIONS_DIR}/{row.id}/{generation}")
    if fallback.is_dir():
        return fallback
    raise FileNotFoundError(f"游戏目录不存在: {row.id}")


def active_index_path(
    root: str | os.PathLike[str], game: str, *, manifest: Any | None = None
) -> Path:
    """返回当前索引文件路径,支持版本化索引与旧 ``index.json`` 布局。

    清单含 ``index`` 时按库根相对路径解析;旧清单缺少该字段时回退到当前游戏根
    下的 ``index.json``。

    Args:
        root: 资源库根目录。
        game: 单段游戏 ID。
        manifest: 可选的已解析清单,省略时从磁盘读取。

    Returns:
        Path: 清单指向的索引文件,或旧布局下的 ``index.json`` 路径。

    Raises:
        ValueError: 游戏 ID 或索引路径不安全。
        FileNotFoundError: 清单无此游戏或旧布局的游戏目录不存在。

    复杂度:
        时间 O(清单大小 + 路径长度),空间 O(路径长度)。
    """
    root = Path(root)
    row = _game_row(root, game, manifest)
    if row.index:
        return _inside_root(root, row.index)
    return active_game_root(root, game, manifest=manifest) / "index.json"


def derived_file_path(
    library_root: str | os.PathLike[str],
    game: str,
    relative: str,
    *,
    manifest: Any | None = None,
) -> Path:
    """解析稳定的 ``derived/<game>/<relative>`` 路径并兼容旧物理布局。

    普通文件依次检查活树派生目录、活树根、旧代际派生目录与游戏级静态目录。
    旧版拆分观看索引作为最后兼容路径。`index.json` 是稳定别名,指向当前游戏索引。

    Args:
        library_root: 资源库根目录。
        game: 单段游戏 ID。
        relative: 相对 `derived/<game>` 的 POSIX 路径。
        manifest: 可选的已解析清单，省略时从磁盘读取。

    Returns:
        Path: 命中的文件；无匹配文件时返回稳定静态路径，供调用方判断缺失。

    Raises:
        ValueError: 游戏 ID、相对路径或解析后路径不安全。
    """
    root = Path(library_root)
    safe_game = normalize_relative(game)
    if "/" in safe_game:
        raise ValueError("游戏 ID 必须是安全的单段路径")
    safe_relative = normalize_relative(relative)
    row = None
    try:
        row = _game_row(root, safe_game, manifest)
        active_root = active_game_root(root, safe_game, manifest=manifest)
    except FileNotFoundError:
        active_root = None

    if safe_relative == "index.json" and active_root is not None:
        return active_index_path(root, safe_game, manifest=manifest)

    candidates: list[Path] = []
    generation = ""
    legacy_view_path: Path | None = None
    if row is not None:
        generation = normalize_relative(row.generation)
        if active_root is not None:
            # 新布局把派生数据随不可变版本保存；分片索引仍位于版本根的 view/ 下。
            candidates.append(active_root / "derived" / Path(*safe_relative.split("/")))
            candidates.append(active_root / Path(*safe_relative.split("/")))
        candidates.append(
            root / "derived" / safe_game / generation / Path(*safe_relative.split("/"))
        )
        if safe_relative.startswith("view/"):
            tail = safe_relative[len("view/"):]
            legacy_view_path = (
                root / "derived" / safe_game / "view" / generation
                / Path(*tail.split("/"))
            )

    static_path = root / "derived" / safe_game / Path(*safe_relative.split("/"))
    candidates.append(static_path)
    if legacy_view_path is not None:
        candidates.append(legacy_view_path)
    for candidate in candidates:
        safe_candidate = _inside_root(root, candidate.relative_to(root).as_posix())
        if safe_candidate.is_file():
            return safe_candidate
    return _inside_root(root, static_path.relative_to(root).as_posix())
