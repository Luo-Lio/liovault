"""活树写入事务与版本化索引测试。"""

import json
import os
from pathlib import Path

import pytest

from core.library import manifest, paths, schema
from core.library.writer import CollisionError, GenerationWriter


def _entry(file):
    """创建引用指定文件的最小完整索引条目。"""
    return schema.IndexEntry("key", "bg", "group", [], [file], [], [], True, {})


def _commit(writer, entries):
    """校验并提交活树索引，返回提交的索引。"""
    index = writer.write_index(schema.SourceRef("v1", "h"), entries)
    assert writer.verify_staging().ok
    writer.commit(index)
    return index


def test_add_file_skips_identical_target(tmp_path):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")

    first = writer.add_file("bg", "texture", "same.png", b"same bytes")
    target = writer.game_root / first.path
    os.utime(target, ns=(1_000_000_000, 1_000_000_000))
    before = target.stat().st_mtime_ns

    second = writer.add_file("bg", "texture", "same.png", b"same bytes")

    assert second == first
    assert target.stat().st_mtime_ns == before
    assert writer.staging_dir == writer.game_root
    assert not (tmp_path / ".staging").exists()


def test_add_file_rejects_different_bytes_same_size(tmp_path, monkeypatch):
    from core.library import paths

    monkeypatch.setattr(paths, "sha8", lambda digest: "deadbeef")
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    writer.add_file("bg", "texture", "same.png", b"one")

    with pytest.raises(CollisionError):
        writer.add_file("bg", "texture", "same.png", b"two")


def test_write_index_creates_versioned_file(tmp_path):
    writer = GenerationWriter(tmp_path, "tskx", "g0007")
    index = writer.write_index(schema.SourceRef("v2", "h2"), [])

    path = tmp_path / "tskx" / "index" / "g0007.json"
    assert json.loads(path.read_text(encoding="utf-8"))["generation"] == "g0007"
    assert path.is_file()
    assert index.generation == "g0007"


def test_write_index_falls_back_when_hardlinks_unsupported(tmp_path, monkeypatch):
    """文件系统不支持硬链接时索引仍以原子改名发布。"""
    def boom(src, dst):
        raise OSError(1, "Incorrect function")

    monkeypatch.setattr("core.library.writer.os.link", boom)
    writer = GenerationWriter(tmp_path, "tskx", "g0007")
    writer.write_index(schema.SourceRef("v2", "h2"), [])

    path = tmp_path / "tskx" / "index" / "g0007.json"
    assert json.loads(path.read_text(encoding="utf-8"))["generation"] == "g0007"
    assert not list((tmp_path / "tskx").rglob("*.part"))


def test_write_index_fallback_never_overwrites_racing_target(tmp_path, monkeypatch):
    """硬链接失败后目标已被别人创建时保留原文件,不覆盖不可变索引。"""
    writer = GenerationWriter(tmp_path, "tskx", "g0007")
    target = tmp_path / "tskx" / "index" / "g0007.json"

    def boom(src, dst):
        Path(dst).write_text("other", encoding="utf-8")
        raise OSError(1, "Incorrect function")

    monkeypatch.setattr("core.library.writer.os.link", boom)
    with pytest.raises(OSError):
        writer.write_index(schema.SourceRef("v2", "h2"), [])
    assert target.read_text(encoding="utf-8") == "other"
    assert not list((tmp_path / "tskx").rglob("*.part"))


def test_register_existing_index_reuses_parsed_index(tmp_path, monkeypatch):
    """登记旧索引时以传入对象建表，不再从磁盘重读活动索引。"""
    first = GenerationWriter(tmp_path, "tskx", "g0001")
    file = first.add_file("bg", "texture", "x.png", b"data")
    index = first.write_index(schema.SourceRef("v1", "h"), [_entry(file)])
    second = GenerationWriter(tmp_path, "tskx", "g0002")

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重读活动索引")

    monkeypatch.setattr(schema.GenerationIndex, "from_dict", classmethod(_boom))
    second.register_existing_index(index)

    assert second.add_file("bg", "texture", "x.png", b"data") == file


def test_verify_staging_trusted_existing_skips_tree_scan(tmp_path, monkeypatch):
    """受信模式复用已校验旧索引，不再遍历整棵活树。"""
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    file = writer.add_file("bg", "texture", "x.png", b"data")
    index = writer.write_index(schema.SourceRef("v1", "h"), [_entry(file)])
    writer.register_existing_index(index)

    def _boom():
        raise AssertionError("受信模式不应遍历整棵树")

    monkeypatch.setattr(writer, "_scan_game_files", _boom)

    assert writer.verify_staging(trusted_existing=True).ok


def test_write_index_matches_schema_to_dict(tmp_path):
    """序列化直出 dataclass 字段，落盘内容与 ``to_dict`` 完全一致。"""
    writer = GenerationWriter(tmp_path, "tskx", "g0007")
    file = writer.add_file("bg", "texture", "x.png", b"data")
    index = writer.write_index(
        schema.SourceRef("v2", "h2"),
        [
            schema.IndexEntry(
                "key", "bg", "group", ["tag"], [file],
                [{"name": "bundle", "sha256": "c" * 64}], ["dep"], True,
                {"k": [1]}, ["issue"],
            )
        ],
    )

    raw = json.loads(
        (tmp_path / "tskx" / "index" / "g0007.json").read_text(encoding="utf-8")
    )

    assert raw == index.to_dict()


def test_scan_game_files_matches_recursive_path_scan_and_skips_next(tmp_path):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    assets = writer.game_root / "assets"
    (assets / "nested").mkdir(parents=True)
    (assets / "Upper.PNG").write_bytes(b"upper")
    (assets / "nested" / "MiXeD.bin").write_bytes(b"mixed bytes")
    (writer.game_root / "index").mkdir()
    (writer.game_root / "index" / "g0001.json").write_bytes(b"index")
    staging_root = writer.game_root / (".NEXT" if os.name == "nt" else ".next")
    staged = staging_root / "derived"
    staged.mkdir(parents=True)
    (staged / "hidden.json").write_bytes(b"staged")

    expected = {}
    for path in writer.game_root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(writer.game_root).as_posix()
        staging_name = relative.split("/", 1)[0]
        if paths.size_table_key(staging_name) == paths.size_table_key(".next"):
            continue
        expected[paths.size_table_key(relative)] = path.stat().st_size

    scanned = writer._scan_game_files()
    assert scanned == expected
    expected_case_key = "assets/upper.png" if os.name == "nt" else "assets/Upper.PNG"
    assert expected_case_key in scanned


def test_scan_game_files_rejects_symlinks_when_supported(tmp_path):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    target = writer.game_root / "assets" / "target.bin"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"target")
    link = writer.game_root / "assets" / "link.bin"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境不能创建文件符号链接: {exc}")

    with pytest.raises(ValueError, match="活树包含符号链接"):
        writer._scan_game_files()


def test_abort_keeps_previous_index_and_assets(tmp_path):
    first_writer = GenerationWriter(tmp_path, "tskx", "g0001")
    old_file = first_writer.add_file("bg", "texture", "old.png", b"old")
    old_index = _commit(first_writer, [_entry(old_file)])
    first_writer.materialize_derived()

    writer = GenerationWriter(tmp_path, "tskx", "g0002")
    new_file = writer.add_file("bg", "texture", "new.png", b"new")
    writer.write_index(schema.SourceRef("v1", "h"), [_entry(new_file)])
    writer.stage_derived("derived/catalog.json", b"staged")
    writer.abort()

    active = manifest.read_manifest(tmp_path).games[0]
    assert active.generation == old_index.generation
    assert (tmp_path / "tskx" / old_file.path).read_bytes() == b"old"
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert not (tmp_path / "tskx" / ".next").exists()
    assert (tmp_path / "tskx" / new_file.path).read_bytes() == b"new"


def test_materialize_derived_replaces_files(tmp_path):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    formal = tmp_path / "tskx" / "derived" / "catalog.json"
    formal.parent.mkdir(parents=True)
    formal.write_bytes(b"old")
    writer.stage_derived("derived/catalog.json", b"new")
    index = writer.write_index(schema.SourceRef("v1", "h"), [])
    assert writer.verify_staging().ok

    writer.commit(index)
    assert writer.materialize_derived() == 1

    assert formal.read_bytes() == b"new"
    assert not (tmp_path / "tskx" / ".next").exists()


def test_stage_derived_batches_transaction_marker_until_commit(tmp_path):
    """分片文件表只在提交前落盘一次，避免每个文件重写整份事务标记。"""
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    writer.stage_derived("derived/a.json", b"a")
    writer.stage_derived("view/chara.json", b"chara")
    marker = writer.derived_staging / ".transaction.json"

    early = json.loads(marker.read_text(encoding="utf-8"))
    assert early["files"] == {}, "暂存阶段不应把每个文件写进标记"

    index = writer.write_index(schema.SourceRef("v1", "h"), [])
    writer.commit(index)
    committed = json.loads(marker.read_text(encoding="utf-8"))
    assert set(committed["files"]) == {"derived/a.json", "view/chara.json"}

    assert writer.materialize_derived() == 2
    assert (writer.game_root / "derived" / "a.json").read_bytes() == b"a"
    assert (writer.game_root / "view" / "chara.json").read_bytes() == b"chara"
    assert not writer.derived_staging.exists()


def test_recovery_replays_post_commit_derived_removals(tmp_path):
    """manifest 已提交而派生文件尚未清理时，writer 重建会幂等完成删除。"""
    first = GenerationWriter(tmp_path, "tskx", "g0001")
    file = first.add_file("bg", "texture", "asset.png", b"asset")
    first.stage_derived("derived/catalog.json", b"old catalog")
    first.stage_derived("derived/stories/removed.json", b"old story")
    old_index = first.write_index(schema.SourceRef("v1", "h"), [_entry(file)])
    assert first.verify_staging().ok
    first.commit(old_index)
    first.materialize_derived()

    writer = GenerationWriter(tmp_path, "tskx", "g0002")
    index = writer.write_index(old_index.source, old_index.entries)
    writer.stage_derived("derived/catalog.json", b"new catalog")
    writer.remove_derived(["derived/stories/removed.json"])
    assert writer.verify_staging().ok
    writer.commit(index)

    staged_catalog = writer.derived_staging / "derived" / "catalog.json"
    live_catalog = writer.game_root / "derived" / "catalog.json"
    os.replace(staged_catalog, live_catalog)

    recovered = GenerationWriter(tmp_path, "tskx", "g0002")

    assert not recovered.derived_staging.exists()
    assert live_catalog.read_bytes() == b"new catalog"
    assert not (recovered.game_root / "derived" / "stories" / "removed.json").exists()


@pytest.mark.parametrize("relative", ["assets/file.bin", "index/g0001.json", "../outside"])
def test_remove_derived_rejects_paths_outside_managed_directories(tmp_path, relative):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")

    with pytest.raises(RuntimeError, match="派生删除路径"):
        writer.remove_derived([relative])

    writer.abort()


def test_verify_staging_checks_references_without_reading_asset_bytes(tmp_path, monkeypatch):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    file = writer.add_file("bg", "texture", "asset.png", b"asset")
    writer.write_index(schema.SourceRef("v1", "h"), [_entry(file)])

    original = type(tmp_path).read_bytes

    def reject_asset_reads(path):
        if path == writer.game_root / file.path:
            raise AssertionError("verify_staging must not read asset bytes")
        return original(path)

    monkeypatch.setattr(type(tmp_path), "read_bytes", reject_asset_reads)
    assert writer.verify_staging().ok


@pytest.mark.parametrize("mutation", ["missing", "size"])
def test_verify_staging_fails_for_missing_or_wrong_size_file(tmp_path, mutation):
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    file = writer.add_file("bg", "texture", "asset.png", b"asset")
    writer.write_index(schema.SourceRef("v1", "h"), [_entry(file)])
    target = writer.game_root / file.path
    if mutation == "missing":
        target.unlink()
    else:
        target.write_bytes(b"other-size")

    report = writer.verify_staging()

    assert not report.ok
    assert report.failures


def test_commit_rejects_invalid_index_and_keeps_manifest_pointer(tmp_path, monkeypatch):
    first = GenerationWriter(tmp_path, "tskx", "g0001")
    file = first.add_file("bg", "texture", "old.png", b"old")
    old_index = _commit(first, [_entry(file)])
    first.materialize_derived()

    writer = GenerationWriter(tmp_path, "tskx", "g0002")
    new_file = writer.add_file("bg", "texture", "new.png", b"new")
    index = writer.write_index(schema.SourceRef("v1", "h"), [_entry(new_file)])
    assert writer.verify_staging().ok
    monkeypatch.setattr(manifest, "commit", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("commit failed")))

    with pytest.raises(OSError, match="commit failed"):
        writer.commit(index)

    assert manifest.read_manifest(tmp_path).games[0].generation == old_index.generation
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
