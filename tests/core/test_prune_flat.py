"""活树索引与内容寻址资产的回收测试。"""

import os
from dataclasses import replace
from pathlib import Path

import pytest

from core.library import prune, schema
from core.library.prune import GcError, apply_gc, plan_gc
from core.library.writer import GenerationWriter


def _publish(root, generation, names):
    """写入并提交一份包含指定资产的版本化索引。"""
    writer = GenerationWriter(root, "tskx", generation)
    files = [
        writer.add_file("bg", "texture", name, payload)
        for name, payload in names
    ]
    entries = [
        schema.IndexEntry(
            f"key-{file.path}", "bg", "group", [], [file], [], [], True, {}
        )
        for file in files
    ]
    index = writer.write_index(schema.SourceRef("v1", "hash"), entries)
    writer.commit(index)
    writer.materialize_derived()
    return index


def test_gc_retains_active_and_previous_index_assets(tmp_path):
    """保留当前版与上一版时，不删除上一版仍引用的资产。"""
    _publish(tmp_path, "g0001", [("retired.png", b"retired")])
    _publish(tmp_path, "g0002", [("previous.png", b"previous")])
    _publish(tmp_path, "g0003", [("active.png", b"active")])
    other = tmp_path / "aoharu" / "assets" / "bg" / "keep.bin"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"other game")

    plan = plan_gc(tmp_path, "tskx", keep_index=1)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert len(plan.assets) == 1
    assert plan.assets[0].endswith("retired.png")
    assert plan.freed_bytes > 0
    apply_gc(tmp_path, plan)

    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0003.json").is_file()
    assert not (tmp_path / "tskx" / plan.assets[0].split("tskx/", 1)[1]).exists()
    assert next((tmp_path / "tskx" / "assets").rglob("previous.png")).is_file()
    assert next((tmp_path / "tskx" / "assets").rglob("active.png")).is_file()
    assert other.read_bytes() == b"other game"


def test_gc_keeps_extra_asset_references(tmp_path):
    """额外引用用于保护索引外的 overlay 资产。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    overlay_asset = tmp_path / "tskx" / "assets" / "other" / "overlay.bin"
    overlay_asset.parent.mkdir(parents=True)
    overlay_asset.write_bytes(b"overlay payload")

    without_extra = plan_gc(tmp_path, "tskx", keep_index=0)
    assert any(path.endswith("other/overlay.bin") for path in without_extra.assets)

    protected = plan_gc(
        tmp_path, "tskx", keep_index=0, extra_assets=["assets/other/overlay.bin"]
    )
    assert not any(path.endswith("other/overlay.bin") for path in protected.assets)
    assert overlay_asset.is_file()


def test_gc_rejects_unsafe_or_scalar_extra_asset_references(tmp_path):
    """额外引用拒绝越界路径与单个字符串，避免误保护或越界。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])

    with pytest.raises(GcError, match="不安全"):
        plan_gc(tmp_path, "tskx", keep_index=0, extra_assets=["../manifest.json"])
    with pytest.raises(GcError, match="路径集合"):
        plan_gc(tmp_path, "tskx", keep_index=0, extra_assets="assets/other/a.bin")


def test_gc_keep_zero_removes_all_but_active_index_and_assets(tmp_path):
    """keep_index=0 只保留清单当前索引。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    active = _publish(tmp_path, "g0002", [("current.png", b"current")])

    plan = plan_gc(tmp_path, "tskx", keep_index=0)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert any(path.endswith("old.png") for path in plan.assets)
    apply_gc(tmp_path, plan)

    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()
    assert all((tmp_path / "tskx" / file.path).is_file() for entry in active.entries for file in entry.files)
    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()


@pytest.mark.parametrize("keep_index", [-1, True, 1.5, None])
def test_gc_rejects_invalid_keep_index(tmp_path, keep_index):
    """保留数只接受非负整数，布尔值与其他标量不作为整数接受。"""
    with pytest.raises(ValueError):
        plan_gc(tmp_path, "tskx", keep_index=keep_index)


@pytest.mark.parametrize("keep_index", [1, 100])
def test_gc_keeps_all_available_indexes_when_limit_is_large(tmp_path, keep_index):
    """保留数覆盖现有索引数量时，计划不删除任何索引或资产。"""
    _publish(tmp_path, "g0001", [("first.png", b"first")])
    _publish(tmp_path, "g0002", [("second.png", b"second")])

    plan = plan_gc(tmp_path, "tskx", keep_index=keep_index)

    assert plan.indexes == []
    assert plan.assets == []
    assert plan.freed_bytes == 0


def test_gc_does_not_delete_when_active_index_is_invalid(tmp_path):
    """活动索引无法解析时拒绝生成删除计划。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    index = tmp_path / "tskx" / "index" / "g0001.json"
    index.write_text("{broken", encoding="utf-8")
    asset = next((tmp_path / "tskx" / "assets").rglob("active.png"))

    with pytest.raises(GcError, match="索引"):
        plan_gc(tmp_path, "tskx", keep_index=0)

    assert asset.is_file()


def test_gc_apply_rejects_stale_plan_after_new_commit(tmp_path):
    """计划生成后活动版本变化时，执行端拒绝删除旧计划中的文件。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0)
    _publish(tmp_path, "g0003", [("new.png", b"new")])

    with pytest.raises(GcError, match="计划已过期"):
        apply_gc(tmp_path, plan)

    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0003.json").is_file()


def test_gc_empty_library_is_a_noop(tmp_path):
    """无清单的空库不触碰磁盘，也不会把未知游戏视作可回收对象。"""
    plan = plan_gc(tmp_path, "tskx", keep_index=1)

    assert plan.active is None
    assert plan.indexes == []
    assert plan.assets == []
    assert plan.freed_bytes == 0


def test_gc_rejects_tampered_plan_before_deleting_anything(tmp_path):
    """执行端重算计划并拒绝被篡改的越界路径。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0)
    poisoned = replace(plan, assets=["tskx/assets/../../manifest.json"])
    manifest_before = (tmp_path / "manifest.json").read_bytes()

    with pytest.raises(GcError, match="计划已过期或被修改"):
        apply_gc(tmp_path, poisoned)

    assert (tmp_path / "manifest.json").read_bytes() == manifest_before
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()


@pytest.mark.skipif(os.name != "nt", reason="大小写折叠只用于 Windows")
def test_plan_gc_matches_casefolded_size_table(tmp_path):
    """Windows 上大小表键按折叠口径比对，大小写不同的资产路径不得误判缺失。"""
    _publish(tmp_path, "g0001", [("Old.PNG", b"old")])
    _publish(tmp_path, "g0002", [("Current.PNG", b"current")])
    sizes = prune._scan_asset_files(tmp_path, tmp_path / "tskx" / "assets")
    folded = {key.casefold(): size for key, size in sizes.items()}

    plan = plan_gc(tmp_path, "tskx", keep_index=0, asset_sizes=folded)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert len(plan.assets) == 1
    assert plan.assets[0].endswith("old.png")
    apply_gc(tmp_path, plan)
    assert not next((tmp_path / "tskx" / "assets").rglob("Old.PNG"), None)


def test_scan_asset_files_matches_recursive_path_scan(tmp_path):
    asset_root = tmp_path / "tskx" / "assets"
    (asset_root / "nested").mkdir(parents=True)
    (asset_root / "Upper.PNG").write_bytes(b"upper")
    (asset_root / "nested" / "MiXeD.bin").write_bytes(b"mixed bytes")

    expected = {}
    for path in asset_root.rglob("*"):
        if path.is_file():
            relative = path.relative_to(asset_root.parent).as_posix()
            expected[prune.size_table_key(relative)] = path.stat().st_size

    assert prune._scan_asset_files(tmp_path, asset_root) == expected


def test_scan_asset_files_rejects_symlinks_when_supported(tmp_path):
    asset_root = tmp_path / "tskx" / "assets"
    asset_root.mkdir(parents=True)
    target = asset_root / "target.bin"
    target.write_bytes(b"target")
    link = asset_root / "link.bin"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境不能创建文件符号链接: {exc}")

    with pytest.raises(GcError, match="资产树含符号链接"):
        prune._scan_asset_files(tmp_path, asset_root)


def test_gc_fails_closed_when_retained_asset_is_missing(tmp_path):
    """保留索引引用的资产缺失时，不删除该游戏中的其他资产或索引。"""
    index = _publish(tmp_path, "g0001", [("previous.png", b"previous")])
    _publish(tmp_path, "g0002", [("active.png", b"active")])
    previous_asset = tmp_path / "tskx" / index.entries[0].files[0].path
    previous_asset.unlink()

    with pytest.raises(GcError, match="保留索引引用的资产缺失或大小不符"):
        plan_gc(tmp_path, "tskx", keep_index=1)

    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()


def test_gc_plan_contains_only_relative_paths(tmp_path):
    """回收计划使用库根相对路径，便于审阅且不泄漏绝对路径。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])

    plan = plan_gc(tmp_path, "tskx", keep_index=0)

    assert all(not Path(path).is_absolute() for path in [*plan.indexes, *plan.assets])

def test_gc_uses_supplied_active_index_without_reparsing(tmp_path, monkeypatch):
    """采集刚写完索引时，回收计划复用内存索引，不再读取活动索引文件。"""
    active = _publish(tmp_path, "g0001", [("current.png", b"current")])

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重新读取活动索引")

    monkeypatch.setattr(prune, "_read_gc_index", _boom)

    plan = plan_gc(tmp_path, "tskx", keep_index=0, active_index=active)

    assert plan.indexes == []
    assert plan.assets == []


def test_apply_gc_reuses_supplied_active_index_without_reparsing(tmp_path, monkeypatch):
    """锁内重核计划也复用活动索引，不再读取活动索引文件。"""
    active = _publish(tmp_path, "g0001", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0, active_index=active)

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重新读取活动索引")

    monkeypatch.setattr(prune, "_read_gc_index", _boom)

    apply_gc(tmp_path, plan, active_index=active)

    assert plan.indexes == []
    assert plan.assets == []


def test_apply_gc_trusted_skips_replanning(tmp_path, monkeypatch):
    """采集锁内复用刚算出的计划，不再整份重算。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0)

    def _boom(*_args, **_kwargs):
        raise AssertionError("受信计划不应重算")

    monkeypatch.setattr(prune, "plan_gc", _boom)
    applied = apply_gc(tmp_path, plan, lock_held=True, trusted=True)

    assert applied.indexes == ["tskx/index/g0001.json"]
    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()


def test_apply_gc_empty_plan_skips_replanning(tmp_path, monkeypatch):
    """空计划直接返回，不读索引也不扫资产树。"""
    _publish(tmp_path, "g0001", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=1)

    def _boom(*_args, **_kwargs):
        raise AssertionError("空计划不应重算")

    monkeypatch.setattr(prune, "plan_gc", _boom)

    assert apply_gc(tmp_path, plan, lock_held=True) == plan


def test_apply_gc_trusted_rejects_cross_game_paths(tmp_path):
    """受信计划仍校验路径属于本游戏，不能删到别的游戏。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0)
    poisoned = replace(plan, assets=["aoharu/assets/bg/keep.bin"])

    with pytest.raises(GcError, match="越界"):
        apply_gc(tmp_path, poisoned, lock_held=True, trusted=True)


def test_apply_gc_trusted_rejects_active_index(tmp_path):
    """受信计划也不允许包含当前活动索引。"""
    active = _publish(tmp_path, "g0001", [("current.png", b"current")])
    plan = plan_gc(tmp_path, "tskx", keep_index=0, active_index=active)
    poisoned = replace(plan, indexes=["tskx/index/g0001.json"])

    with pytest.raises(GcError, match="活动索引"):
        apply_gc(tmp_path, poisoned, lock_held=True, trusted=True)

    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()


def test_plan_gc_reuses_supplied_asset_sizes(tmp_path, monkeypatch):
    """采集刚扫过活树时，回收规划复用大小表，不再重扫资产树。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])
    sizes = prune._scan_asset_files(tmp_path, tmp_path / "tskx" / "assets")

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重扫资产树")

    monkeypatch.setattr(prune, "_scan_asset_files", _boom)

    plan = plan_gc(tmp_path, "tskx", keep_index=0, asset_sizes=sizes)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert any(path.endswith("old.png") for path in plan.assets)


def test_plan_gc_rejects_missing_asset_with_supplied_sizes(tmp_path):
    """传入的大小表缺保留资产时仍拒绝规划，不因跳过扫描而放行。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])

    with pytest.raises(GcError, match="保留索引引用的资产缺失或大小不符"):
        plan_gc(tmp_path, "tskx", keep_index=1, asset_sizes={})


def test_gc_rejects_mismatched_active_index(tmp_path):
    """传入的活动索引身份不符时拒绝生成计划。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    stale = _publish(tmp_path, "g0002", [("current.png", b"current")])
    _publish(tmp_path, "g0003", [("new.png", b"new")])

    with pytest.raises(GcError, match="活动索引身份"):
        plan_gc(tmp_path, "tskx", keep_index=0, active_index=stale)


def test_trusted_gc_plans_by_index_diff_without_asset_scan(tmp_path, monkeypatch):
    """受信模式按索引差集规划，不扫描整棵资产树。"""
    _publish(tmp_path, "g0001", [("old.png", b"old")])
    _publish(tmp_path, "g0002", [("current.png", b"current")])

    def _boom(*_args, **_kwargs):
        raise AssertionError("受信模式不应扫描资产树")

    monkeypatch.setattr(prune, "_scan_asset_files", _boom)

    plan = plan_gc(tmp_path, "tskx", keep_index=0, trusted_indexes=True)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert len(plan.assets) == 1 and plan.assets[0].endswith("old.png")
    apply_gc(tmp_path, plan, lock_held=True, trusted=True)
    assert not (tmp_path / plan.assets[0]).exists()
    assert next((tmp_path / "tskx" / "assets").rglob("current.png")).is_file()


def test_trusted_gc_keeps_asset_shared_with_retained_index(tmp_path):
    """差集回收不删仍被保留索引引用的资产。"""
    _publish(tmp_path, "g0001", [("shared.png", b"shared")])
    _publish(tmp_path, "g0002", [("shared.png", b"shared")])

    plan = plan_gc(tmp_path, "tskx", keep_index=0, trusted_indexes=True)

    assert plan.indexes == ["tskx/index/g0001.json"]
    assert plan.assets == []


def test_trusted_gc_reclaims_named_assets_unless_referenced(tmp_path):
    """显式候选只在不再被保留索引引用时回收。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    orphan = tmp_path / "tskx" / "assets" / "other" / "orphan.bin"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"orphan")

    plan = plan_gc(
        tmp_path,
        "tskx",
        keep_index=0,
        trusted_indexes=True,
        reclaim_assets=["assets/other/orphan.bin"],
    )

    assert plan.assets == ["tskx/assets/other/orphan.bin"]
    apply_gc(tmp_path, plan, lock_held=True, trusted=True)
    assert not orphan.exists()
