import json

import pytest

from core.library.layout import active_game_root, derived_file_path
from core.library.manifest import activate, read_manifest
from core.library.migration import apply_migration, plan_migration
from core.library.schema import GenerationIndex, SourceRef


def _publish_pointer(root, game="tskx", generation="g0002"):
    """建立最小的有效激活版本索引。"""
    generation_root = root / "generations" / game / generation
    generation_root.mkdir(parents=True)
    (generation_root / "index.json").write_text(
        json.dumps({
            "schema": 1,
            "game": game,
            "generation": generation,
            "source": {"asset_version": "v2", "catalog_hash": "hash"},
            "entries": [],
        }),
        encoding="utf-8",
    )
    index = GenerationIndex(1, game, generation, SourceRef("v2", "hash"), [])
    activate(root, game, generation, index)


def test_active_game_root_reads_legacy_generation_layout(tmp_path):
    """旧清单里的代际路径仍能解析到原目录。"""
    _publish_pointer(tmp_path)

    assert active_game_root(tmp_path, "tskx") == tmp_path / "generations" / "tskx" / "g0002"


def test_active_game_root_reads_flat_current_layout(tmp_path):
    """manifest 指向的固定游戏目录优先于旧代际目录。"""
    _publish_pointer(tmp_path)
    current = tmp_path / "tskx"
    current.mkdir()
    (current / "index.json").write_text(
        json.dumps({"schema": 1, "game": "tskx", "generation": "g0002", "entries": []}),
        encoding="utf-8",
    )
    manifest = read_manifest(tmp_path)
    manifest.games[0].path = "tskx"

    assert active_game_root(tmp_path, "tskx", manifest=manifest) == current


def test_active_game_root_rejects_manifest_path_escape(tmp_path):
    """清单路径不得把读操作引出库根。"""
    _publish_pointer(tmp_path)
    manifest = read_manifest(tmp_path)
    manifest.games[0].path = "../outside"

    with pytest.raises(ValueError):
        active_game_root(tmp_path, "tskx", manifest=manifest)


def test_derived_file_path_prefers_active_version_then_legacy_then_static(tmp_path):
    """新旧版本派生数据和固定派生文件按确定顺序读取。"""
    _publish_pointer(tmp_path)
    versioned = tmp_path / "generations" / "tskx" / "g0002" / "derived" / "catalog.json"
    legacy = tmp_path / "derived" / "tskx" / "g0002" / "catalog.json"
    static = tmp_path / "derived" / "tskx" / "book.json"
    for path, value in ((versioned, "versioned"), (legacy, "legacy"), (static, "static")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")

    assert derived_file_path(tmp_path, "tskx", "catalog.json").read_text(encoding="utf-8") == "versioned"
    versioned.unlink()
    assert derived_file_path(tmp_path, "tskx", "catalog.json").read_text(encoding="utf-8") == "legacy"
    assert derived_file_path(tmp_path, "tskx", "book.json").read_text(encoding="utf-8") == "static"
    with pytest.raises(ValueError):
        derived_file_path(tmp_path, "tskx", "../secret.json")


def test_derived_file_path_reads_legacy_split_view_layout(tmp_path):
    """旧观看层按代际分目录时仍能从稳定相对路径读取。"""
    _publish_pointer(tmp_path)
    legacy = tmp_path / "derived" / "tskx" / "view" / "g0002" / "index.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy-view", encoding="utf-8")

    assert derived_file_path(tmp_path, "tskx", "view/index.json").read_text(encoding="utf-8") == "legacy-view"


def test_derived_file_path_resolves_stable_full_index_alias(tmp_path):
    """固定观看路径中的 index.json 指向当前激活索引。"""
    _publish_pointer(tmp_path)

    assert derived_file_path(tmp_path, "tskx", "index.json") == (
        tmp_path / "generations" / "tskx" / "g0002" / "index.json"
    )


def test_migration_dry_run_does_not_move_legacy_derived_files(tmp_path):
    """默认迁移计划只报告数量和体积，不改动原目录。"""
    _publish_pointer(tmp_path)
    source = tmp_path / "derived" / "tskx" / "view" / "g0002"
    source.mkdir(parents=True)
    (source / "index.json").write_text('{"source_generation":"g0002"}', encoding="utf-8")

    plan = plan_migration(tmp_path)

    assert len(plan.moves) == 1
    assert plan.bytes_to_move > 0
    assert source.is_dir()
    assert not (tmp_path / "generations" / "tskx" / "g0002" / "derived" / "view").exists()


def test_migration_apply_moves_data_into_internal_version_and_is_idempotent(tmp_path):
    """显式执行后派生文件进入当前版本，重复迁移不再产生计划。"""
    _publish_pointer(tmp_path)
    source = tmp_path / "derived" / "tskx" / "view" / "g0002"
    source.mkdir(parents=True)
    (source / "index.json").write_text('{"source_generation":"g0002"}', encoding="utf-8")

    moved = apply_migration(tmp_path, plan_migration(tmp_path))

    destination = tmp_path / "generations" / "tskx" / "g0002" / "derived" / "view"
    assert moved == 1
    assert not source.exists()
    assert (destination / "index.json").read_text(encoding="utf-8") == '{"source_generation":"g0002"}'
    assert plan_migration(tmp_path).moves == []


def test_migration_refuses_collision_without_moving_any_source(tmp_path):
    """发现目标已存在时整个计划失败，不做部分移动。"""
    _publish_pointer(tmp_path)
    source = tmp_path / "derived" / "tskx" / "g0002"
    source.mkdir(parents=True)
    (source / "catalog.json").write_text("old", encoding="utf-8")
    destination = tmp_path / "generations" / "tskx" / "g0002" / "derived"
    destination.mkdir(parents=True)
    (destination / "catalog.json").write_text("new", encoding="utf-8")

    with pytest.raises(RuntimeError, match="目标已存在"):
        apply_migration(tmp_path, plan_migration(tmp_path))

    assert source.is_dir()
    assert (destination / "catalog.json").read_text(encoding="utf-8") == "new"


def test_migration_plan_includes_legacy_catalog_and_view_directories(tmp_path):
    """计划同时识别两种旧目录布局，且只统计真实文件字节。"""
    _publish_pointer(tmp_path)
    catalog = tmp_path / "derived" / "tskx" / "g0002"
    view = tmp_path / "derived" / "tskx" / "view" / "g0002"
    catalog.mkdir(parents=True)
    view.mkdir(parents=True)
    (catalog / "catalog.json").write_bytes(b"abc")
    (view / "index.json").write_bytes(b"12345")

    plan = plan_migration(tmp_path)

    assert len(plan.moves) == 2
    assert plan.bytes_to_move == 8
    assert {move.destination for move in plan.moves} == {
        tmp_path / "generations" / "tskx" / "g0002" / "derived",
        tmp_path / "generations" / "tskx" / "g0002" / "derived" / "view",
    }


def test_migration_apply_rechecks_stale_plan_before_moving(tmp_path):
    """计划生成后出现目标冲突时，执行前重新检查并保留全部源数据。"""
    _publish_pointer(tmp_path)
    source = tmp_path / "derived" / "tskx" / "g0002"
    source.mkdir(parents=True)
    (source / "catalog.json").write_text("old", encoding="utf-8")
    plan = plan_migration(tmp_path)
    destination = tmp_path / "generations" / "tskx" / "g0002" / "derived"
    destination.mkdir()

    with pytest.raises(RuntimeError, match="目标已存在"):
        apply_migration(tmp_path, plan)

    assert source.is_dir()
    assert not any(destination.iterdir())
