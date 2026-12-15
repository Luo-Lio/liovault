"""活树索引的快速与全量校验测试。"""

import hashlib
import json
from pathlib import Path

import pytest

from collector import cli
from core.library import manifest, schema
from core.library.verify import verify_generation, verify_index_tree, verify_tree


def _make_index(game, generation, files):
    """为文件记录构造 GenerationIndex。"""
    entries = [
        schema.IndexEntry(
            key,
            "bg",
            "fixture",
            [],
            [schema.LibraryFile(path, "binary", size, digest)],
            [],
            list(depends_on),
            complete,
            {},
        )
        for key, path, size, digest, depends_on, complete in files
    ]
    return schema.GenerationIndex(
        schema.SCHEMA, game, generation, schema.SourceRef("v1", "hash"), entries
    )


def _publish_flat(root, *, game="tskx", generation="g0001", file_data=b"data"):
    """写入一棵活树、版本化索引与清单指针。"""
    game_root = root / game
    asset_path = "assets/fixture.bin"
    asset = game_root / asset_path
    asset.parent.mkdir(parents=True, exist_ok=True)
    asset.write_bytes(file_data)
    index = _make_index(
        game,
        generation,
        [("asset", asset_path, len(file_data), hashlib.sha256(file_data).hexdigest(), (), True)],
    )
    index_relative = f"{game}/index/{generation}.json"
    index_path = root / index_relative
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index.to_dict()), encoding="utf-8")
    manifest.commit(
        root,
        game,
        generation=generation,
        index_path=index_relative,
        index=index,
    )
    return game_root, asset, index_path


def test_fast_verify_accepts_same_size_different_content(tmp_path, monkeypatch):
    """快速口径不读资产字节，全量口径能发现同长度内容变化。"""
    _game_root, asset, _index_path = _publish_flat(tmp_path)
    asset.write_bytes(b"evil")

    with monkeypatch.context() as patch:
        patch.setattr(
            Path,
            "read_bytes",
            lambda _path: pytest.fail("快速校验读取了资产内容"),
        )
        fast_report = verify_generation(tmp_path, "tskx")

    full_report = verify_generation(tmp_path, "tskx", full=True)
    assert fast_report.ok and fast_report.checked == 1
    assert not full_report.ok
    assert any("SHA-256" in failure for failure in full_report.failures)


def test_fast_verify_fails_on_missing_file_and_size_mismatch(tmp_path):
    """快速口径报告缺文件与文件长度错误。"""
    game_root = tmp_path / "tskx"
    existing = game_root / "assets" / "wrong-size.bin"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"x")
    index = _make_index(
        "tskx",
        "g0001",
        [
            ("missing", "assets/missing.bin", 3, "0" * 64, (), True),
            ("wrong-size", "assets/wrong-size.bin", 4, "0" * 64, (), True),
        ],
    )
    index_path = game_root / "index" / "g0001.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text(json.dumps(index.to_dict()), encoding="utf-8")
    manifest.commit(
        tmp_path,
        "tskx",
        generation="g0001",
        index_path="tskx/index/g0001.json",
        index=index,
    )

    report = verify_generation(tmp_path, "tskx")

    assert not report.ok
    assert any("缺文件" in failure for failure in report.failures)
    assert any("字节数不符" in failure for failure in report.failures)


def test_verify_generation_resolves_versioned_index(tmp_path):
    """未指定代际时按清单的版本化索引校验活树。"""
    _game_root, _asset, index_path = _publish_flat(tmp_path)
    stale_index = index_path.parent.parent / "index.json"
    stale_index.write_text("{}", encoding="utf-8")

    report = verify_generation(tmp_path, "tskx")

    assert report.ok
    assert report.checked == 1


def test_verify_tree_uses_versioned_index(tmp_path):
    """verify_tree 可直接校验含 index/<generation>.json 的活树根。"""
    game_root, _asset, _index_path = _publish_flat(tmp_path)

    report = verify_tree(game_root, "tskx", "g0001", full=False)

    assert report.ok and report.checked == 1


def test_verify_tree_reuses_supplied_index(tmp_path, monkeypatch):
    """传入已解析索引时不再重读版本化索引文件。"""
    game_root, _asset, index_path = _publish_flat(tmp_path)
    index = schema.GenerationIndex.from_dict(
        json.loads(index_path.read_text(encoding="utf-8"))
    )

    def _boom(*_args, **_kwargs):
        raise AssertionError("不应重解析索引")

    monkeypatch.setattr(schema.GenerationIndex, "from_dict", classmethod(_boom))

    report = verify_tree(game_root, "tskx", "g0001", full=False, index=index)

    assert report.ok and report.checked == 1


def test_verify_rejects_duplicate_index_keys(tmp_path):
    """索引自洽检查拒绝重复 key。"""
    game_root = tmp_path / "tskx"
    game_root.mkdir()
    duplicate = schema.IndexEntry("same", "bg", "fixture", [], [], [], [], False, {})
    index = schema.GenerationIndex(
        schema.SCHEMA,
        "tskx",
        "g0001",
        schema.SourceRef("v1", "hash"),
        [duplicate, schema.IndexEntry.from_dict(duplicate.to_dict())],
    )
    index_path = game_root / "index" / "g0001.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text(json.dumps(index.to_dict()), encoding="utf-8")

    report = verify_tree(game_root, "tskx", "g0001", full=False)

    assert not report.ok
    assert any("key 重复" in failure for failure in report.failures)


def test_verify_index_tree_remains_full(tmp_path):
    """旧目录校验入口继续执行 SHA-256 全量核对。"""
    _game_root, _asset, index_path = _publish_flat(tmp_path)
    legacy_root = tmp_path / "legacy"
    legacy_root.mkdir()
    (legacy_root / "index.json").write_bytes(index_path.read_bytes())
    (legacy_root / "assets").mkdir()
    (legacy_root / "assets" / "fixture.bin").write_bytes(b"evil")

    report = verify_index_tree(legacy_root, "tskx", "g0001")

    assert not report.ok
    assert any("SHA-256" in failure for failure in report.failures)


def test_verify_cli_default_is_fast_and_full_flag_is_strict(tmp_path, capsys):
    """verify 默认走快速口径，--full 才执行摘要校验。"""
    _game_root, asset, _index_path = _publish_flat(tmp_path)
    asset.write_bytes(b"evil")

    assert cli.main(["verify", "--library", str(tmp_path), "--game", "tskx"]) == 0
    assert "全部通过" in capsys.readouterr().out
    assert cli.main([
        "verify", "--full", "--library", str(tmp_path), "--game", "tskx"
    ]) == 1
    assert "SHA-256" in capsys.readouterr().err
