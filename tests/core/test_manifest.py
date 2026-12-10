# tests/core/test_manifest.py
import json

import pytest

from core.library import manifest, schema


def test_read_manifest_missing_returns_none(tmp_path):
    assert manifest.read_manifest(tmp_path) is None

def test_read_manifest_incompatible_schema_raises(tmp_path):
    (tmp_path / "manifest.json").write_text('{"schema": 99, "games": []}', encoding="utf-8")
    with pytest.raises(schema.IncompatibleLibrary):
        manifest.read_manifest(tmp_path)

def test_manifest_roundtrip_atomic(tmp_path):
    m = schema.Manifest(schema.SCHEMA, "0.0.1", "2026-10-15T00:00:00Z",
                        [schema.ManifestGame("tskx", "g0001", "generations/tskx/g0001", "v1", 3, True)])
    manifest.write_manifest_atomic(tmp_path, m)
    assert manifest.read_manifest(tmp_path) == m and not list(tmp_path.glob("*.tmp"))

def test_generation_id_next_skips_existing_dirs(tmp_path):
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)
    (tmp_path / "generations" / "tskx" / "g0002").mkdir()
    assert manifest.generation_id_next(tmp_path, "tskx") == "g0003"
    assert manifest.generation_id_next(tmp_path, "other") == "g0001"

def _write_index(lib, game, gen, version="v1"):
    d = lib / "generations" / game / gen
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.json").write_text(json.dumps(
        {"schema": schema.SCHEMA, "game": game, "generation": gen,
         "source": {"asset_version": version, "catalog_hash": "h"}, "entries": []}), encoding="utf-8")
    return schema.GenerationIndex(schema.SCHEMA, game, gen, schema.SourceRef(version, "h"), [])

def test_activate_requires_index_json(tmp_path):
    idx = schema.GenerationIndex(schema.SCHEMA, "tskx", "g0001", schema.SourceRef("v1", "h"), [])
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)   # 只有目录
    with pytest.raises(FileNotFoundError):
        manifest.activate(tmp_path, "tskx", "g0001", idx)

def test_activate_rejects_mismatched_index(tmp_path):
    _write_index(tmp_path, "tskx", "g0001")
    bad = schema.GenerationIndex(schema.SCHEMA, "tskx", "g9999", schema.SourceRef("v1", "h"), [])
    with pytest.raises(ValueError):
        manifest.activate(tmp_path, "tskx", "g0001", bad)

def test_activate_rejects_disk_index_content_mismatch(tmp_path):
    # 磁盘 index.json 的 generation 与目录/参数不一致 -> 拒绝(校验的是磁盘内容,不是内存对象)
    d = tmp_path / "generations" / "tskx" / "g0001"
    d.mkdir(parents=True)
    (d / "index.json").write_text(json.dumps(
        {"schema": schema.SCHEMA, "game": "tskx", "generation": "g9999",
         "source": {"asset_version": "v1", "catalog_hash": "h"}, "entries": []}), encoding="utf-8")
    ok = schema.GenerationIndex(schema.SCHEMA, "tskx", "g0001", schema.SourceRef("v1", "h"), [])
    with pytest.raises(ValueError):
        manifest.activate(tmp_path, "tskx", "g0001", ok)


def test_index_entry_closure_issues_roundtrip(tmp_path):
    entry = schema.IndexEntry(
        "k", "bg", "g", [], [], [], [], False, {}, ["truncated:a.bundle"]
    )
    index = schema.GenerationIndex(
        schema.SCHEMA, "tskx", "g0001", schema.SourceRef("v1", "h"), [entry]
    )
    generation_dir = tmp_path / "generations" / "tskx" / "g0001"
    generation_dir.mkdir(parents=True)
    index_path = generation_dir / "index.json"
    index_path.write_text(json.dumps(index.to_dict()), encoding="utf-8")

    loaded = schema.GenerationIndex.from_dict(
        json.loads(index_path.read_text(encoding="utf-8"))
    )
    assert loaded.entries[0].closure_issues == ["truncated:a.bundle"]

def test_activate_replaces_existing_game_entry(tmp_path):
    idx1 = _write_index(tmp_path, "tskx", "g0001")
    manifest.activate(tmp_path, "tskx", "g0001", idx1)
    idx2 = _write_index(tmp_path, "tskx", "g0002")
    m = manifest.activate(tmp_path, "tskx", "g0002", idx2)
    assert len(m.games) == 1 and m.games[0].generation == "g0002"      # 替换,不追加


def _write_index_entries(lib, entries, version="v1"):
    """把原始条目字典列表写进 ``generations/tskx/g0001/index.json``(只造盘,不返回对象)。"""
    d = lib / "generations" / "tskx" / "g0001"
    d.mkdir(parents=True, exist_ok=True)
    (d / "index.json").write_text(json.dumps(
        {"schema": schema.SCHEMA, "game": "tskx", "generation": "g0001",
         "source": {"asset_version": version, "catalog_hash": "h"}, "entries": entries}),
        encoding="utf-8")


def _entry(key, complete=True):
    """构造磁盘 index.json 用的原始条目字典(不经过 dataclass,模拟"盘上事实")。"""
    return {"key": key, "kind": "bg", "group": "g", "tags": [], "files": [],
            "source_bundles": [], "depends_on": [], "complete": complete, "ext": {}, "closure_issues": []}


def _memory_index(keys):
    """构造内存中的 GenerationIndex:条目一律自称 complete=True,用于对照磁盘事实。"""
    return schema.GenerationIndex(schema.SCHEMA, "tskx", "g0001", schema.SourceRef("v1", "h"),
                                  [schema.IndexEntry(k, "bg", "g", [], [], [], [], True, {}, []) for k in keys])


def test_activate_derives_entry_count_from_disk_not_memory(tmp_path):
    _write_index_entries(tmp_path, [_entry("k1")])                     # 磁盘 1 条
    m = manifest.activate(tmp_path, "tskx", "g0001", _memory_index(["k1", "k2"]))   # 内存 2 条
    assert (m.games[0].entry_count, m.games[0].complete) == (1, True)


def test_activate_derives_asset_version_from_disk_not_memory(tmp_path):
    _write_index_entries(tmp_path, [_entry("k1")], version="v2")
    m = manifest.activate(tmp_path, "tskx", "g0001", _memory_index(["k1"]))        # 内存仍是 v1
    assert m.games[0].source_asset_version == "v2"


def test_activate_empty_generation_is_not_complete(tmp_path):
    _write_index_entries(tmp_path, [])
    m = manifest.activate(tmp_path, "tskx", "g0001", _memory_index([]))
    assert (m.games[0].entry_count, m.games[0].complete) == (0, False)


def test_activate_all_incomplete_on_disk_is_not_complete(tmp_path):
    _write_index_entries(tmp_path, [_entry("k1", complete=False)])
    m = manifest.activate(tmp_path, "tskx", "g0001", _memory_index(["k1"]))        # 内存自称 complete
    assert (m.games[0].entry_count, m.games[0].complete) == (1, False)
