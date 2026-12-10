"""活树布局的清单字段与提交测试。"""

import json

import pytest

from core.library import manifest, schema


def _generation_index(game: str, generation: str) -> schema.GenerationIndex:
    """构造指定身份的空索引。"""
    return schema.GenerationIndex(
        schema.SCHEMA, game, generation, schema.SourceRef("v1", "hash"), []
    )


def _write_index(root, game: str, generation: str, index=None):
    """将索引写入活树的版本化索引路径。"""
    index = index or _generation_index(game, generation)
    target = root / game / "index" / f"{generation}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(index.to_dict()), encoding="utf-8")
    return target


def test_manifest_game_keeps_index_field(tmp_path):
    """提交后清单记录活树目录与版本化索引路径。"""
    index = _generation_index("tskx", "g0001")
    _write_index(tmp_path, "tskx", "g0001", index)

    committed = manifest.commit(
        tmp_path,
        "tskx",
        generation="g0001",
        index_path="tskx/index/g0001.json",
        index=index,
    )

    item = manifest.read_manifest(tmp_path).games[0]
    assert committed.games[0] == item
    assert item.path == "tskx"
    assert item.index == "tskx/index/g0001.json"


def test_generation_id_next_prefers_manifest_value(tmp_path):
    """有效清单代际编号优先于目录中更大的孤立版本。"""
    current = schema.Manifest(
        schema.SCHEMA,
        "0.0.1",
        "2026-11-07T00:00:00Z",
        [schema.ManifestGame("tskx", "g0007", "tskx", "v1", 0, False)],
    )
    manifest.write_manifest_atomic(tmp_path, current)
    _write_index(tmp_path, "tskx", "g0099")
    (tmp_path / "generations" / "tskx" / "g0100").mkdir(parents=True)

    assert manifest.generation_id_next(tmp_path, "tskx") == "g0008"


def test_generation_id_next_skips_an_orphan_at_the_next_number(tmp_path):
    """活跃版本后的孤儿索引占用了编号时，分配器必须跳过该编号。"""
    current = schema.Manifest(
        schema.SCHEMA,
        "0.0.1",
        "2026-11-07T00:00:00Z",
        [schema.ManifestGame("tskx", "g0001", "tskx", "v1", 0, False)],
    )
    manifest.write_manifest_atomic(tmp_path, current)
    _write_index(tmp_path, "tskx", "g0002")

    assert manifest.generation_id_next(tmp_path, "tskx") == "g0003"


def test_generation_id_next_scans_index_dir_without_manifest_value(tmp_path):
    """清单没有有效版本号时先扫描活树索引目录。"""
    current = schema.Manifest(
        schema.SCHEMA,
        "0.0.1",
        "2026-11-07T00:00:00Z",
        [schema.ManifestGame("tskx", "", "tskx", "v1", 0, False)],
    )
    manifest.write_manifest_atomic(tmp_path, current)
    _write_index(tmp_path, "tskx", "g0003")
    (tmp_path / "generations" / "tskx" / "g0008").mkdir(parents=True)

    assert manifest.generation_id_next(tmp_path, "tskx") == "g0004"


def test_generation_id_next_falls_back_to_legacy_generation_dir(tmp_path):
    """清单与活树索引都没有编号时扫描旧代际目录。"""
    (tmp_path / "generations" / "tskx" / "g0002").mkdir(parents=True)
    (tmp_path / "generations" / "tskx" / "g0005").mkdir()

    assert manifest.generation_id_next(tmp_path, "tskx") == "g0006"


def test_commit_rejects_index_identity_mismatch(tmp_path):
    """磁盘索引身份不符时拒绝提交且不改清单。"""
    original = schema.Manifest(
        schema.SCHEMA,
        "0.0.1",
        "2026-11-07T00:00:00Z",
        [schema.ManifestGame("tskx", "g0001", "generations/tskx/g0001", "v1", 0, False)],
    )
    manifest.write_manifest_atomic(tmp_path, original)
    wrong_disk_index = _generation_index("tskx", "g0002")
    _write_index(tmp_path, "tskx", "g0001", wrong_disk_index)
    memory_index = _generation_index("tskx", "g0001")

    with pytest.raises(ValueError):
        manifest.commit(
            tmp_path,
            "tskx",
            generation="g0001",
            index_path="tskx/index/g0001.json",
            index=memory_index,
        )

    assert manifest.read_manifest(tmp_path) == original


def test_commit_rejects_memory_index_identity_mismatch(tmp_path):
    """内存索引身份不符时拒绝提交。"""
    _write_index(tmp_path, "tskx", "g0001")

    with pytest.raises(ValueError):
        manifest.commit(
            tmp_path,
            "tskx",
            generation="g0001",
            index_path="tskx/index/g0001.json",
            index=_generation_index("tskx", "g0002"),
        )


def test_commit_accepts_verified_disk_index_without_reparsing(tmp_path, monkeypatch):
    """调用方传入已校验的磁盘索引时，不再整份重解析。"""
    index = _generation_index("tskx", "g0001")
    _write_index(tmp_path, "tskx", "g0001", index)

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重新解析磁盘索引")

    monkeypatch.setattr(manifest.GenerationIndex, "from_dict", classmethod(_boom))
    monkeypatch.setattr(manifest, "_check_disk_index", _boom)

    committed = manifest.commit(
        tmp_path,
        "tskx",
        generation="g0001",
        index_path="tskx/index/g0001.json",
        index=index,
        disk_index=index,
    )

    assert committed.games[0].index == "tskx/index/g0001.json"
    assert committed.games[0].entry_count == 0


def test_commit_rejects_mismatched_verified_disk_index(tmp_path):
    """已校验索引与内存索引不一致时仍拒绝提交。"""
    index = _generation_index("tskx", "g0001")
    _write_index(tmp_path, "tskx", "g0001", index)

    with pytest.raises(ValueError):
        manifest.commit(
            tmp_path,
            "tskx",
            generation="g0001",
            index_path="tskx/index/g0001.json",
            index=index,
            disk_index=_generation_index("tskx", "g0002"),
        )


def test_legacy_manifest_without_index_field_still_loads(tmp_path):
    """旧清单缺少 index 键时按空字符串读取。"""
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "schema": schema.SCHEMA,
            "tool_version": "0.0.1",
            "generated_at": "2026-11-07T00:00:00Z",
            "games": [{
                "id": "tskx",
                "generation": "g0001",
                "path": "generations/tskx/g0001",
                "source_asset_version": "v1",
                "entry_count": 0,
                "complete": False,
            }],
        }),
        encoding="utf-8",
    )

    assert manifest.read_manifest(tmp_path).games[0].index == ""


def test_activate_keeps_legacy_generation_layout(tmp_path):
    """旧 activate 入口仍写入代际目录路径且不设置 index。"""
    generation = "g0001"
    index = _generation_index("tskx", generation)
    legacy_root = tmp_path / "generations" / "tskx" / generation
    legacy_root.mkdir(parents=True)
    (legacy_root / "index.json").write_text(json.dumps(index.to_dict()), encoding="utf-8")

    active = manifest.activate(tmp_path, "tskx", generation, index)

    assert active.games[0].path == "generations/tskx/g0001"
    assert active.games[0].index == ""
