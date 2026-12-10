#!/usr/bin/env python3
"""按当前代码重建库内的观看层分片(含语音按前缀拆片)。

采集发布时会自动生成 ``<game>/view/*.json``;本工具用于把**已经发布**的库
补到同一形态。典型场景是语音拆片上线后,旧库仍是整片 ``voice.json``:不重建
的话播放页只能退回整片,拆分不会生效。

写入顺序是「子分片 → 清单 → 清理旧片」:清单最后原子替换,中途失败时旧清单
仍指向旧文件,不会出现半份新分片被当成完整一代的情况。

用法::

    python LioVault/tools/rebuild_view_shards.py --library-root data/library-root
    python LioVault/tools/rebuild_view_shards.py --library-root data/library-root --game tskx
    python LioVault/tools/rebuild_view_shards.py --library-root data/library-root --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.fsutil import atomic_write_bytes
from core.library import view_index
from core.library.layout import active_game_root, active_index_path
from core.library.manifest import read_manifest


class RebuildError(ValueError):
    """输入库不可重建(清单、索引或分片结构不符)。"""


def _game_row(manifest: Any, game: str) -> Any:
    """从库指针里取指定游戏的激活条目。

    Args:
        manifest: :func:`core.library.manifest.read_manifest` 的结果。
        game: 游戏 id。

    Returns:
        object: 带 ``generation`` / ``path`` 的清单条目。

    Raises:
        RebuildError: 清单为空、没有该游戏,或条目缺路径/版本。

    复杂度:
        时间 O(游戏数),空间 O(1)。
    """
    for row in getattr(manifest, "games", ()) or ():
        if row.id == game:
            if not row.generation or not row.path:
                raise RebuildError(f"清单里 {game} 缺 generation/path")
            return row
    raise RebuildError(f"清单里没有游戏 {game}")


def _load_index(root: Path, game: str, manifest: Any) -> tuple[dict[str, Any], list[Any]]:
    """读当前激活索引,返回文档与条目表。

    Args:
        root: 库根。
        game: 游戏 id。
        manifest: 已解析的库指针。

    Returns:
        tuple: ``(索引文档, entries)``。

    Raises:
        RebuildError: 索引缺失、不是对象或 ``entries`` 不是数组。

    复杂度:
        时间/空间 O(索引大小)。
    """
    path = active_index_path(root, game, manifest=manifest)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RebuildError(f"找不到当前索引: {path}") from exc
    except ValueError as exc:
        raise RebuildError(f"索引不是合法 JSON: {path}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
        raise RebuildError(f"索引结构不符(缺 entries): {path}")
    return doc, doc["entries"]


def _write_atomic(path: Path, payload: bytes) -> None:
    """同目录唯一临时文件落盘后原子替换。

    Args:
        path: 目标文件。
        payload: 完整字节。

    Raises:
        OSError: 写入或替换失败。

    复杂度:
        时间 O(payload),空间同阶。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, payload, fsync=False)


def rebuild_game(
    root: Path,
    game: str,
    *,
    dry_run: bool = False,
    split_voice: bool | None = None,
) -> dict[str, Any]:
    """重建一个游戏的观看层分片。

    Args:
        root: 库根目录。
        game: 游戏 id。
        dry_run: 为 ``True`` 时只算不写。
        split_voice: 是否按前缀拆语音;``None`` 按条目数自动判断。

    Returns:
        dict: ``generation`` / ``shards`` / ``voiceShards`` / ``bytes`` /
        ``largest`` / ``removed``。

    Raises:
        RebuildError: 清单、索引或分片结构不符。
        OSError: 读写失败。

    复杂度:
        时间 O(索引大小 + 分片正文大小),空间 O(分片正文大小)。
    """
    manifest = read_manifest(root)
    if manifest is None:
        raise RebuildError(f"库根没有 manifest.json: {root}")
    row = _game_row(manifest, game)
    tree = active_game_root(root, game, manifest=manifest)
    doc, entries = _load_index(root, game, manifest)
    source = doc.get("source")
    asset_version = source.get("asset_version", "") if isinstance(source, dict) else ""
    if not isinstance(asset_version, str):
        asset_version = ""

    docs = view_index.build_shards(
        entries,
        game=game,
        generation=row.generation,
        asset_version=asset_version,
        split_voice=split_voice,
    )
    encoded = view_index.encode_shards(docs)
    payloads = dict(encoded)
    view_dir = tree / view_index.VIEW_DIR
    manifest_name = f"{view_index.VIEW_DIR}/{view_index.MANIFEST_NAME}"
    new_files = {
        Path(relpath).name
        for relpath, _ in encoded
        if relpath != manifest_name
    }

    old = view_index.read_shard_manifest(view_dir)
    old_files = {
        shard["file"] for shard in view_index.shard_files(old)
    } if old is not None else set()
    removed = sorted(old_files - new_files)

    voice_shards = sum(
        1 for relpath, _ in encoded
        if relpath != manifest_name and Path(relpath).name.startswith("voice-"))
    largest_rel, largest_bytes = max(
        ((relpath, len(payload)) for relpath, payload in encoded if relpath != manifest_name),
        key=lambda item: item[1],
        default=("", 0),
    )
    stats = {
        "generation": row.generation,
        "shards": len(new_files),
        "voiceShards": voice_shards,
        "bytes": sum(len(payload) for _, payload in encoded),
        "largest": Path(largest_rel).name if largest_rel else "",
        "largestBytes": largest_bytes,
        "removed": removed,
        "dryRun": dry_run,
    }
    if dry_run:
        return stats

    for relpath, payload in encoded:
        if relpath == manifest_name:
            continue
        # encode_shards 的路径相对**游戏树**,不是库根。
        _write_atomic(tree / relpath, payload)
    # 清单最后写:它指向的子分片必须已经全部落盘。
    _write_atomic(view_dir / view_index.MANIFEST_NAME, payloads[manifest_name])
    for name in removed:
        target = view_dir / name
        if target.is_file():
            target.unlink()
    return stats


def rebuild_library(
    root: Path,
    games: Sequence[str] | None,
    *,
    dry_run: bool = False,
    split_voice: bool | None = None,
) -> list[dict[str, Any]]:
    """重建整个库或指定游戏的观看层分片。

    Args:
        root: 库根目录。
        games: 游戏 id 列表;``None`` 表示清单里的全部游戏。
        dry_run: 为 ``True`` 时只算不写。
        split_voice: 是否按前缀拆语音;``None`` 按条目数自动判断。

    Returns:
        list[dict]: 每个游戏一份统计。

    Raises:
        RebuildError: 清单缺失或指定游戏不存在。
        OSError: 读写失败。

    复杂度:
        时间 O(所有索引大小 + 分片正文大小),空间 O(单个游戏的分片正文)。
    """
    manifest = read_manifest(root)
    if manifest is None:
        raise RebuildError(f"库根没有 manifest.json: {root}")
    selected = list(games) if games else [row.id for row in manifest.games]
    if not selected:
        raise RebuildError("清单里没有游戏")
    return [
        rebuild_game(root, game, dry_run=dry_run, split_voice=split_voice)
        for game in selected
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口。

    Args:
        argv: 参数列表;``None`` 取 ``sys.argv``。

    Returns:
        int: 0 成功;2 输入不可用(原因写到 stderr)。

    复杂度:
        时间 O(所有索引大小 + 分片正文大小),空间 O(单个游戏的分片正文)。
    """
    parser = argparse.ArgumentParser(description="重建观看层分片(语音按前缀拆片)")
    parser.add_argument("--library-root", type=Path, default=Path("data/library-root"))
    parser.add_argument("--game", action="append", default=None,
                        help="只重建指定游戏;可重复,省略表示全部")
    parser.add_argument("--dry-run", action="store_true", help="只统计,不写文件")
    voice = parser.add_mutually_exclusive_group()
    voice.add_argument("--split-voice", dest="split_voice", action="store_true", default=None,
                       help="强制按前缀拆语音")
    voice.add_argument("--no-split-voice", dest="split_voice", action="store_false",
                       help="强制保留整片语音")
    args = parser.parse_args(argv)

    try:
        results = rebuild_library(
            args.library_root, args.game, dry_run=args.dry_run, split_voice=args.split_voice)
    except (RebuildError, OSError, view_index.ViewIndexError) as exc:
        print(f"重建失败: {exc}", file=sys.stderr)
        return 2

    for item in results:
        suffix = "(dry-run)" if item["dryRun"] else ""
        removed = f"; 清理旧片 {len(item['removed'])} 个" if item["removed"] else ""
        print(
            f"{item['generation']}: {item['shards']} 片"
            f"(语音 {item['voiceShards']}),共 {item['bytes']} 字节,"
            f"最大 {item['largest']} {item['largestBytes']} 字节"
            f"{removed} {suffix}".rstrip()
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
