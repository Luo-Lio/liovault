# tests/core/test_writer.py
import json
import os
from pathlib import Path

import pytest

from core.library import manifest, schema
from core.library.writer import (
    CollisionError,
    GenerationWriter,
    list_orphan_generations,
    sweep_staging,
)


def test_path_is_relative_to_generation_root(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"one")
    assert f.path == "assets/bg/" + f.sha256[:8] + "/x.png" and f.role == "texture"
    assert (w.staging_dir / f.path).read_bytes() == b"one"

def test_same_content_different_name_keeps_distinct_paths(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    a = w.add_file("bg", "texture", "x.png", b"same")
    b = w.add_file("bg", "texture", "y.png", b"same")
    assert a.path != b.path

def test_same_name_same_content_reuses_path(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    assert (w.add_file("bg", "texture", "x.png", b"s").path ==
            w.add_file("bg", "texture", "x.png", b"s").path)

def test_prefix_collision_raises(tmp_path, monkeypatch):
    import core.library.paths as paths
    monkeypatch.setattr(paths, "sha8", lambda d: "deadbeef")
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    w.add_file("bg", "texture", "x.png", b"one")
    with pytest.raises(CollisionError):
        w.add_file("bg", "texture", "x.png", b"two")

def test_publish_commits_versioned_index_and_materializes_derived(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"one")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})],
    )
    w.stage_derived("derived/catalog.json", b"derived")

    w.publish()

    active = manifest.read_manifest(tmp_path).games[0]
    assert active.generation == "g0001"
    assert active.index == "tskx/index/g0001.json"
    assert (tmp_path / active.index).is_file()
    assert (tmp_path / "tskx" / f.path).read_bytes() == b"one"
    assert (tmp_path / "tskx" / "derived" / "catalog.json").read_bytes() == b"derived"
    assert not (tmp_path / "tskx" / ".next").exists()


def test_drop_unreferenced_defers_asset_collection_to_gc(tmp_path):
    """提交前的兼容清理入口不删资产，回收由提交后的索引级 GC 处理。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    kept = w.add_file("bg", "texture", "kept.png", b"kept")
    dropped = w.add_file("bg", "texture", "dropped.png", b"dropped")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("kept", "bg", "g", [], [kept], [], [], True, {})],
    )

    assert w.drop_unreferenced() == 0
    assert (w.staging_dir / kept.path).is_file()
    assert (w.staging_dir / dropped.path).is_file()
    assert (w.staging_dir / "index" / "g0001.json").is_file()


def test_drop_unreferenced_keeps_unreferenced_viewer_ext_for_verify(tmp_path):
    """观看扩展不属于素材清理范围，仍应由暂存校验报告未引用。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    asset = w.add_file("bg", "texture", "kept.png", b"kept")
    viewer_ext = w.add_viewer_ext("unlisted.json", b"{}")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("kept", "bg", "g", [], [asset], [], [], True, {})],
    )

    assert w.drop_unreferenced() == 0
    assert (w.derived_staging / viewer_ext.path).is_file()
    report = w.verify_staging()
    assert not report.ok
    assert any("观看扩展未被索引引用" in failure for failure in report.failures)


def test_drop_unreferenced_without_index_is_fail_safe(tmp_path):
    """缺少索引时不删除任何暂存文件。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    asset = w.add_file("bg", "texture", "asset.png", b"asset")
    native_ui = w.add_raw("native-ui/unlisted.json", b"{}", "text")

    assert w.drop_unreferenced() == 0
    assert (w.staging_dir / asset.path).is_file()
    assert (w.staging_dir / native_ui.path).is_file()


def test_drop_unreferenced_keeps_all_referenced_assets(tmp_path):
    """索引引用的全部素材都必须保留。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    first = w.add_file("bg", "texture", "first.png", b"first")
    second = w.add_file("bg", "texture", "second.png", b"second")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("all", "bg", "g", [], [first, second], [], [], True, {})],
    )

    assert w.drop_unreferenced() == 0
    assert (w.staging_dir / first.path).is_file()
    assert (w.staging_dir / second.path).is_file()
    assert w.verify_staging().ok


def test_drop_unreferenced_does_not_unlink_assets(tmp_path, monkeypatch):
    """兼容清理入口不直接删除文件，避免破坏仍被旧索引引用的资产。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    kept = w.add_file("bg", "texture", "kept.png", b"kept")
    dropped = w.add_file("bg", "texture", "dropped.png", b"dropped")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("kept", "bg", "g", [], [kept], [], [], True, {})],
    )
    def reject_unlink(*args, **kwargs):
        raise AssertionError("drop_unreferenced must not delete files")

    monkeypatch.setattr(Path, "unlink", reject_unlink)
    assert w.drop_unreferenced() == 0
    assert (w.staging_dir / kept.path).is_file()
    assert (w.staging_dir / dropped.path).is_file()

def test_rollback_publish_refuses_to_undo_manifest_commit(tmp_path):
    """manifest 提交是唯一提交点，提交后的索引与资产不执行回滚。"""
    previous = GenerationWriter(tmp_path, "tskx", "g0001")
    previous_file = previous.add_file("bg", "texture", "old.png", b"old")
    previous.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("old", "bg", "g", [], [previous_file], [], [], True, {})],
    )
    previous.publish()

    w = GenerationWriter(tmp_path, "tskx", "g0002")
    f = w.add_file("bg", "texture", "x.png", b"one")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})],
    )
    w.publish()
    with pytest.raises(RuntimeError, match="清单提交"):
        w.rollback_publish()

    active = manifest.read_manifest(tmp_path).games[0]
    assert active.generation == "g0002"
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()
    assert (tmp_path / "tskx" / previous_file.path).is_file()
    assert (tmp_path / "tskx" / f.path).is_file()

def test_abort_cleans_only_this_transaction(tmp_path):
    previous = GenerationWriter(tmp_path, "tskx", "g0001")
    previous_file = previous.add_file("bg", "texture", "old.png", b"old")
    previous.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("old", "bg", "g", [], [previous_file], [], [], True, {})],
    )
    previous.publish()

    w = GenerationWriter(tmp_path, "tskx", "g0002")
    new_file = w.add_file("bg", "texture", "new.png", b"new")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("new", "bg", "g", [], [new_file], [], [], True, {})],
    )
    w.stage_derived("derived/catalog.json", b"staged")
    w.abort()

    assert manifest.read_manifest(tmp_path).games[0].generation == "g0001"
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "tskx" / previous_file.path).is_file()
    assert (tmp_path / "tskx" / "index" / "g0002.json").is_file()
    assert (tmp_path / "tskx" / new_file.path).is_file()
    assert not (tmp_path / "tskx" / ".next").exists()

def test_interrupted_before_commit_leaves_uncommitted_asset_but_no_pointer(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    file = w.add_file("bg", "texture", "x.png", b"one")
    assert (tmp_path / "tskx" / file.path).is_file()
    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    assert not (tmp_path / "manifest.json").exists()

def test_sweep_staging_and_orphan_listing(tmp_path):
    (tmp_path / ".staging" / "tskx-g0001-old").mkdir(parents=True)
    assert sweep_staging(tmp_path) == 1
    (tmp_path / "generations" / "tskx" / "g0009").mkdir(parents=True)
    assert list_orphan_generations(tmp_path, "tskx") == ["g0009"]   # 硬崩溃窗口可检出


# --- 硬链接去重 ---------------------------------------------------------
# 前置:活跃代际(经 manifest.activate 激活)与新代际写入同路径同内容时,
# add_raw 用 os.link 零拷贝;链接失败回退复制并记账。


def _publish(root, game, gen_id, content: bytes):
    """提交一个单文件活树索引,返回已提交索引。"""
    w = GenerationWriter(root, game, gen_id)
    f = w.add_file("bg", "texture", "x.png", content)
    index = w.write_index(schema.SourceRef("v1", "h"),
                          [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})])
    assert w.verify_staging().ok
    w.publish()
    return index


def test_same_content_reuses_active_asset_path(tmp_path):
    """同路径同内容复用活树资产，不另建副本。"""
    content = b"shared-bytes" * 8
    _publish(tmp_path, "tskx", "g0001", content)
    old_index = manifest.read_manifest(tmp_path).games[0]
    old = tmp_path / "tskx" / "assets" / "bg"
    old_file = next(old.rglob("x.png"))
    old_inode = os.stat(old_file).st_ino
    old_link_count = os.stat(old_file).st_nlink
    w = GenerationWriter(tmp_path, "tskx", "g0002")
    f = w.add_file("bg", "texture", "x.png", content)
    new_file = w.staging_dir / f.path
    assert new_file == old_file
    assert os.stat(new_file).st_ino == old_inode
    assert os.stat(new_file).st_nlink == old_link_count
    index = w.write_index(schema.SourceRef("v1", "h"),
                          [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})])
    assert w.verify_staging().ok
    w.publish()
    assert old_index.generation == "g0001"
    assert index.generation == "g0002"
    assert manifest.read_manifest(tmp_path).games[0].generation == "g0002"
    from core.library.verify import verify_generation
    assert verify_generation(tmp_path, "tskx", "g0002").ok


def test_changed_content_at_existing_raw_path_is_rejected(tmp_path):
    """固定路径已有不同内容时拒绝覆盖，保护活索引引用的字节。"""
    first = GenerationWriter(tmp_path, "tskx", "g0001")
    old = first.add_raw("stories/a/b.json", b"old", "text")
    index = first.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("story", "other", "g", [], [old], [], [], True, {})],
    )
    first.publish()

    w = GenerationWriter(tmp_path, "tskx", "g0002")
    with pytest.raises(CollisionError):
        w.add_raw("stories/a/b.json", b"new", "text")
    assert (tmp_path / "tskx" / old.path).read_bytes() == b"old"
    assert manifest.read_manifest(tmp_path).games[0].generation == index.generation


def test_raw_replace_refreshes_fixed_path_document(tmp_path):
    """显式 replace 时原地刷新固定路径，引用该路径的目录与剧情不用改。"""
    first = GenerationWriter(tmp_path, "tskx", "g0001")
    old = first.add_raw("derived/portraits/abc.json", b'{"old":true}', "text")
    first.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("derived/portraits/abc.json", "other", "g", [], [old], [], [], True, {})],
    )
    first.publish()

    w = GenerationWriter(tmp_path, "tskx", "g0002")
    new = w.add_raw("derived/portraits/abc.json", b'{"old":false}', "text", replace=True)
    assert new.path == old.path
    assert new.sha256 != old.sha256
    assert (tmp_path / "tskx" / new.path).read_bytes() == b'{"old":false}'
    index = w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("derived/portraits/abc.json", "other", "g", [], [new], [], [], True, {})],
    )
    assert w.verify_staging().ok
    w.publish()
    assert index.generation == "g0002"


def test_atomic_asset_write_failure_cleans_temporary_file(tmp_path, monkeypatch):
    """活树文件两种发布方式都失败时清理临时文件并保留失败状态。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")

    def boom(src, dst):
        raise OSError("link not supported")

    def replace_boom(src, dst):
        raise OSError("replace not supported")

    monkeypatch.setattr("core.library.writer.os.link", boom)
    monkeypatch.setattr("core.library.writer.os.replace", replace_boom)
    with pytest.raises(OSError, match="replace not supported"):
        w.add_file("bg", "texture", "x.png", b"one")
    assert not list((tmp_path / "tskx").rglob("*.part"))
    assert not list((tmp_path / "tskx").rglob("x.png"))


def test_asset_write_falls_back_when_hardlinks_unsupported(tmp_path, monkeypatch):
    """文件系统不支持硬链接(exFAT/FAT32、部分网络盘)时改用原子改名落位。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")

    def boom(src, dst):
        raise OSError(1, "Incorrect function")

    monkeypatch.setattr("core.library.writer.os.link", boom)
    file = w.add_file("bg", "texture", "x.png", b"one")
    assert (w.game_root / file.path).read_bytes() == b"one"
    assert not list((tmp_path / "tskx").rglob("*.part"))


def test_view_shards_land_in_the_generation_and_pass_verify(tmp_path):
    """观看层分片随代际一起发布:通过发布闸门,且落在 ``view/`` 下。

    分片是"观看层读的第二份文件",必须和索引同一次事务落盘 —— 分开写就会留下
    "新索引配旧分片"的窗口。
    """
    w = GenerationWriter(tmp_path, "tskx", "g0051")
    f = w.add_file("chara", "texture", "c.png", b"png")
    index = w.write_index(
        schema.SourceRef("v9", "h"),
        [schema.IndexEntry("Assets/chara.png", "chara", "g", [], [f], [], [], True, {})],
    )
    written = w.add_view_shards(index)

    assert [item.path for item in written] == ["view/index.json", "view/chara.json"]
    assert w.verify_staging().ok          # 分片进了记账集合,不被当成来路不明的文件
    w.publish()

    generation = tmp_path / "tskx"
    manifest_doc = json.loads((generation / "view" / "index.json").read_text(encoding="utf-8"))
    assert manifest_doc["generation"] == "g0051"
    assert manifest_doc["source_asset_version"] == "v9"
    assert manifest_doc["counts"] == {"entries": 1, "kinds": {"chara": 1}}
    shard = json.loads((generation / "view" / "chara.json").read_text(encoding="utf-8"))
    assert shard["entries"][0]["key"] == "Assets/chara.png"


def test_publish_rechecks_staged_view_shards_before_commit(tmp_path):
    """提交会重新校验派生暂存，不能沿用先前校验结果。"""
    w = GenerationWriter(tmp_path, "tskx", "g0051")
    f = w.add_file("bg", "texture", "x.png", b"one")
    index = w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})],
    )
    w.add_view_shards(index)
    assert w.verify_staging().ok
    shard = w.derived_staging / "view" / "bg.json"
    shard.unlink()
    with pytest.raises(RuntimeError, match="提交前快速校验失败"):
        w.publish()
    assert manifest.read_manifest(tmp_path) is None
    assert (tmp_path / "tskx" / "index" / "g0051.json").is_file()
