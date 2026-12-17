"""残留资源清理计划与执行的核心测试。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from core.library import schema
from core.library.cleanup import (
    CleanupError,
    apply_game_cleanup,
    apply_library_cleanup,
    discover_cleanup_games,
    plan_game_cleanup,
    plan_library_cleanup,
)
from core.library.writer import GenerationWriter


def _asset(root: Path, game: str, kind: str, name: str, data: bytes) -> Path:
    """在游戏资产桶中写入一个不受索引引用的普通文件并返回路径。"""
    path = root / game / "assets" / kind / "or00" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _publish(root: Path, generation: str, names, *, game: str = "tskx"):
    """写入并提交一份包含指定资产的版本化索引。"""
    writer = GenerationWriter(root, game, generation)
    files = [writer.add_file("bg", "texture", name, payload) for name, payload in names]
    entries = [
        schema.IndexEntry(
            f"key-{library_file.path}", "bg", "group", [], [library_file], [], [], True, {}
        )
        for library_file in files
    ]
    index = writer.write_index(schema.SourceRef("v1", "hash"), entries)
    writer.commit(index)
    writer.materialize_derived()
    return index


def _write_overlay(root: Path, game: str, generation: str, assets: list[str]) -> None:
    """写一份引用指定资产的增量观看清单。"""
    overlay = root / game / "derived" / "view" / "overlay.json"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        json.dumps(
            {
                "schema": 1,
                "game": game,
                "generation": generation,
                "entries": [
                    {"key": "overlay-key", "files": [{"path": path} for path in assets]}
                ],
            }
        ),
        encoding="utf-8",
    )


def _write_next(
    root: Path,
    game: str,
    *,
    generation: str,
    files: dict[str, bytes],
    remove: list[str] | None = None,
) -> Path:
    """手工构造一份带事务标记的 ``.next`` 暂存目录。"""
    next_dir = root / game / ".next"
    metadata = {}
    for relative, payload in files.items():
        target = next_dir / Path(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        metadata[relative] = {
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    marker = {
        "generation": generation,
        "index": f"{game}/index/{generation}.json",
        "files": metadata,
        "remove": list(remove or ()),
    }
    (next_dir / ".transaction.json").write_text(
        json.dumps(marker), encoding="utf-8"
    )
    return next_dir


def test_cleanup_keeps_active_and_three_previous_indexes(tmp_path: Path):
    """保留当前索引与最近 3 个旧索引，删除更旧索引及其独占资产与空目录。"""
    for number in range(1, 6):
        _publish(tmp_path, f"g{number:04d}", [(f"old{number}.png", f"data{number}".encode())])
    orphan_asset = _asset(tmp_path, "tskx", "other", "stray.bin", b"stray")

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.kind == "installed"
    assert plan.active == "g0005"
    assert plan.kept_indexes == ("g0002", "g0003", "g0004", "g0005")
    assert plan.index_files == ("tskx/index/g0001.json",)
    assert plan.counts == {
        "indexes": 1,
        "assets": 2,
        "staging": 0,
        "temp": 0,
        "dirs": plan.dirs_count,
    }
    assert plan.dirs_count > 0
    assert plan.has_work
    assert plan.freed_bytes > 0

    applied = apply_game_cleanup(tmp_path, plan)

    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    for number in range(2, 6):
        assert (tmp_path / "tskx" / "index" / f"g{number:04d}.json").is_file()
    assert list((tmp_path / "tskx" / "assets").rglob("old1.png")) == []
    assert not orphan_asset.exists()
    for number in range(2, 6):
        assert next((tmp_path / "tskx" / "assets").rglob(f"old{number}.png")).is_file()
    assert applied.removed_files == plan.planned_files
    assert applied.removed_dirs == plan.dirs_count
    assert applied.freed_bytes == plan.freed_bytes


def test_cleanup_removes_orphan_indexes_above_active(tmp_path: Path):
    """编号大于当前索引的索引视为失败提交遗留的孤儿索引并删除。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    orphan_index = tmp_path / "tskx" / "index" / "g0002.json"
    orphan_index.write_text("{not valid json", encoding="utf-8")
    orphan_asset = _asset(tmp_path, "tskx", "bg", "orphan.bin", b"orphan")

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.index_files == ("tskx/index/g0002.json",)
    assert plan.asset_files == ("tskx/assets/bg/or00/orphan.bin",)
    apply_game_cleanup(tmp_path, plan)

    assert not orphan_index.exists()
    assert not orphan_asset.exists()
    assert next((tmp_path / "tskx" / "assets").rglob("active.png")).is_file()


@pytest.mark.parametrize("damage", ["missing", "resized"])
def test_cleanup_rejects_kept_asset_problems(tmp_path: Path, damage: str):
    """保留索引引用的资产缺失或字节不符时拒绝生成清理计划。"""
    _publish(tmp_path, "g0001", [("active.png", b"active payload")])
    asset = next((tmp_path / "tskx" / "assets").rglob("active.png"))
    if damage == "missing":
        asset.unlink()
    else:
        asset.write_bytes(b"short")

    with pytest.raises(CleanupError, match="引用的资产缺失或大小不符"):
        plan_game_cleanup(tmp_path, "tskx")


def test_cleanup_protects_overlay_assets(tmp_path: Path):
    """overlay 清单引用的资产即使不在索引里也不得删除。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    overlay_asset = _asset(tmp_path, "tskx", "other", "overlay.bin", b"overlay")
    plain_asset = _asset(tmp_path, "tskx", "other", "plain.bin", b"plain")
    _write_overlay(
        tmp_path,
        "tskx",
        "g0001",
        ["assets/other/or00/overlay.bin", "derived/ignored.json"],
    )

    plan = plan_game_cleanup(tmp_path, "tskx")
    assert plan.asset_files == ("tskx/assets/other/or00/plain.bin",)
    apply_game_cleanup(tmp_path, plan)

    assert overlay_asset.is_file()
    assert not plain_asset.exists()


def test_cleanup_rejects_malformed_overlay(tmp_path: Path):
    """损坏的增量观看清单无法确认引用，拒绝清理。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    overlay = tmp_path / "tskx" / "derived" / "view" / "overlay.json"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text("{broken", encoding="utf-8")

    with pytest.raises(CleanupError, match="增量观看清单"):
        plan_game_cleanup(tmp_path, "tskx")


@pytest.mark.parametrize(
    "document",
    [
        {"schema": 2, "game": "tskx", "entries": []},
        {"schema": 1, "game": "aoharu", "entries": []},
        {"schema": 1, "game": "tskx", "entries": {}},
        {"schema": 1, "game": "tskx", "entries": ["not-an-object"]},
        {
            "schema": 1,
            "game": "tskx",
            "entries": [{"key": "k", "files": "not-a-list"}],
        },
        {
            "schema": 1,
            "game": "tskx",
            "entries": [{"key": "k", "files": [{"path": 3}]}],
        },
    ],
)
def test_cleanup_rejects_overlay_with_invalid_structure(tmp_path: Path, document):
    """overlay 身份、条目、文件表或路径无效时一并拒绝清理。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    overlay = tmp_path / "tskx" / "derived" / "view" / "overlay.json"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(CleanupError, match="增量观看清单"):
        plan_game_cleanup(tmp_path, "tskx")


def test_cleanup_rejects_symlink_in_assets(tmp_path: Path):
    """资产树含符号链接时 fail-closed，不跟随也不删除。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"outside")
    link = tmp_path / "tskx" / "assets" / "other" / "or00" / "link.bin"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境无法创建符号链接")
    if not link.is_symlink():
        pytest.skip("当前环境未创建真实符号链接")

    with pytest.raises(CleanupError, match="符号链接或重解析点"):
        plan_game_cleanup(tmp_path, "tskx")

    assert outside.is_file()


def test_cleanup_deletes_stale_next_staging(tmp_path: Path):
    """事务标记身份不匹配的 ``.next`` 按残留整体删除。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    next_dir = _write_next(
        tmp_path,
        "tskx",
        generation="g0000",
        files={"derived/stale.json": b"stale"},
    )

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.recover_staging is False
    assert plan.staging_mode == "delete"
    assert plan.counts["staging"] == 2
    assert plan.dirs_count == 2
    assert plan.freed_bytes > 0
    apply_game_cleanup(tmp_path, plan)

    assert not next_dir.exists()
    assert not (tmp_path / "tskx" / "derived" / "stale.json").exists()


def test_cleanup_materializes_matching_next_staging(tmp_path: Path):
    """事务标记与当前清单匹配的 ``.next`` 物化到游戏树并按暂存移除计数。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    payload = b'{"kind":"demo"}'
    next_dir = _write_next(
        tmp_path,
        "tskx",
        generation="g0001",
        files={"derived/demo.json": payload},
    )

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.recover_staging is True
    assert plan.staging_mode == "recover"
    assert plan.counts["staging"] == 2
    assert plan.dirs_count == 2
    assert plan.freed_bytes == 0

    applied = apply_game_cleanup(tmp_path, plan)

    assert not next_dir.exists()
    assert (tmp_path / "tskx" / "derived" / "demo.json").read_bytes() == payload
    assert applied.removed_files == 2
    assert applied.removed_dirs == 2
    assert applied.freed_bytes == 0


def test_cleanup_rejects_malformed_matching_next_transaction(tmp_path: Path):
    """身份匹配但文件表无效的 ``.next`` 拒绝恢复与删除。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    next_dir = tmp_path / "tskx" / ".next"
    next_dir.mkdir()
    (next_dir / ".transaction.json").write_text(
        json.dumps(
            {
                "generation": "g0001",
                "index": "tskx/index/g0001.json",
                "files": {"derived/a.json": {"bytes": "bad", "sha256": "bad"}},
                "remove": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(CleanupError, match="派生暂存"):
        plan_game_cleanup(tmp_path, "tskx")


def test_cleanup_removes_temp_files_but_keeps_referenced_tmp_asset(tmp_path: Path):
    """已知临时文件被清理，被保留索引引用的 .tmp 资产不受影响。"""
    _publish(tmp_path, "g0001", [("keep.tmp", b"real asset")])
    game_root = tmp_path / "tskx"
    writer_temp = game_root / "derived" / ".doc.json.0123456789abcdef0123456789abcdef.part"
    writer_temp.parent.mkdir(parents=True, exist_ok=True)
    writer_temp.write_bytes(b"writer")
    fsutil_temp = game_root / ".manifest.json.abc123.tmp"
    fsutil_temp.write_bytes(b"fsutil")
    seed_temp = game_root / "index" / (
        "g0001.json.part-0123456789abcdef0123456789abcdef"
    )
    seed_temp.write_bytes(b"seed")

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.counts["temp"] == 3
    assert not any(path.endswith("keep.tmp") for path in plan.temp_files)
    assert plan.asset_files == ()
    apply_game_cleanup(tmp_path, plan)

    assert not writer_temp.exists()
    assert not fsutil_temp.exists()
    assert not seed_temp.exists()
    assert next((game_root / "assets").rglob("keep.tmp")).is_file()


def test_library_cleanup_removes_staging_and_root_temp(tmp_path: Path):
    """库根清理删除 .staging 全部内容与根目录临时文件。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    nested = tmp_path / ".staging" / "old" / "g0000"
    nested.mkdir(parents=True)
    (nested / "asset.bin").write_bytes(b"staged")
    (tmp_path / ".staging" / "loose.txt").write_text("loose", encoding="utf-8")
    root_temp = tmp_path / ".manifest.json.abc123.tmp"
    root_temp.write_bytes(b"temp")
    seed_temp = tmp_path / "library.json.part-0123456789abcdef0123456789abcdef"
    seed_temp.write_bytes(b"seed")

    plan = plan_library_cleanup(tmp_path)

    assert plan.staging_files == (".staging/loose.txt", ".staging/old/g0000/asset.bin")
    assert plan.dirs_count == 3
    assert plan.temp_files == (".manifest.json.abc123.tmp", "library.json.part-0123456789abcdef0123456789abcdef")
    assert plan.has_work
    applied = apply_library_cleanup(tmp_path, plan)

    assert not (tmp_path / ".staging").exists()
    assert not root_temp.exists()
    assert not seed_temp.exists()
    assert applied.removed_files == 4
    assert applied.removed_dirs == 3
    assert applied.freed_bytes == plan.freed_bytes


def test_library_cleanup_rejects_symlink_staging(tmp_path: Path):
    """``.staging`` 是符号链接或重解析点时拒绝清理。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    try:
        os.symlink(outside, tmp_path / ".staging", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境无法创建符号链接")
    if not (tmp_path / ".staging").is_symlink():
        pytest.skip("当前环境未创建真实符号链接")

    with pytest.raises(CleanupError, match="库暂存路径不是普通目录"):
        plan_library_cleanup(tmp_path)

    assert (outside / "keep.txt").is_file()


def test_orphan_game_discovery_and_plan(tmp_path: Path):
    """清单已登记的安装游戏与未登记的游戏目录都能识别并清理残留。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    orphan_root = tmp_path / "leftover"
    (orphan_root / "index").mkdir(parents=True)
    (orphan_root / "index" / "g0001.json").write_text("{broken", encoding="utf-8")
    orphan_asset = _asset(tmp_path, "leftover", "bg", "old.bin", b"old")

    assert discover_cleanup_games(tmp_path) == ["leftover", "tskx"]

    plan = plan_game_cleanup(tmp_path, "leftover")
    assert plan.kind == "orphan"
    assert plan.active is None
    assert plan.index_files == ("leftover/index/g0001.json",)
    assert plan.asset_files == ("leftover/assets/bg/or00/old.bin",)
    apply_game_cleanup(tmp_path, plan)

    assert not (orphan_root / "index" / "g0001.json").exists()
    assert not orphan_asset.exists()
    assert orphan_root.is_dir()


def test_discover_returns_empty_without_manifest(tmp_path: Path):
    """缺少清单时不能把游戏目录误判为孤儿并清理。"""
    orphan_root = tmp_path / "leftover"
    (orphan_root / "index").mkdir(parents=True)
    assert discover_cleanup_games(tmp_path) == []

    with pytest.raises(CleanupError, match="清单"):
        plan_game_cleanup(tmp_path, "leftover")


@pytest.mark.skipif(os.name != "nt", reason="大小写折叠只用于 Windows")
def test_cleanup_deletes_asset_using_disk_casing(tmp_path: Path):
    """Windows 上保留索引可匹配不同大小写，但删除计划使用磁盘真实大小写。"""
    _publish(tmp_path, "g0001", [("Active.PNG", b"active")])
    old = _asset(tmp_path, "tskx", "bg", "MixCase.Tmp", b"old")
    # 让该资产名是普通非临时文件，避免命中临时文件分类。
    renamed = old.with_name("MixCase.PNG")
    old.rename(renamed)

    plan = plan_game_cleanup(tmp_path, "tskx")

    assert plan.asset_files == ("tskx/assets/bg/or00/MixCase.PNG",)
    apply_game_cleanup(tmp_path, plan)
    assert not renamed.exists()
