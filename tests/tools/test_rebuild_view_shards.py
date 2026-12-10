"""``tools/rebuild_view_shards.py`` 用例。

覆盖:旧整片语音被拆成前缀子分片、旧清单里的片在重建后清理、dry-run 不落盘、
未知游戏报可读错误。
"""

import json

import pytest

from tools.rebuild_view_shards import RebuildError, rebuild_game, rebuild_library


def _entry(key: str, kind: str, path: str) -> dict:
    """造一条最小索引条目。

    Args:
        key: 条目 key。
        kind: 类别。
        path: 落盘相对路径。

    Returns:
        dict: 条目字典。
    """
    return {
        "key": key,
        "kind": kind,
        "group": "grp",
        "tags": [],
        "files": [{"role": "audio" if kind == "voice" else "texture", "path": path}],
    }


def _library(tmp_path) -> "object":
    """建一个只有 tskx/g0001 的最小库。

    Args:
        tmp_path: pytest 临时目录。

    Returns:
        Path: 库根。
    """
    root = tmp_path / "lib"
    tree = root / "tskx"
    (tree / "index").mkdir(parents=True)
    manifest = {
        "schema": 1,
        "tool_version": "0.0.1",
        "generated_at": "2026-01-01T00:00:00Z",
        "games": [
            {
                "id": "tskx",
                "generation": "g0001",
                "path": "tskx",
                "source_asset_version": "v1",
                "entry_count": 3,
                "complete": True,
                "index": "tskx/index/g0001.json",
            }
        ],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    index = {
        "schema": 1,
        "game": "tskx",
        "generation": "g0001",
        "source": {"asset_version": "v1"},
        "entries": [
            _entry(
                "Assets/AssetBundles/Sound/Voice/MainScenario/MainScenario0001/a014_002_0001.ogg",
                "voice", "assets/voice/ab/a014_002_0001.m4a"),
            _entry(
                "Assets/AssetBundles/Sound/Voice/MainScenario/MainScenario0001/a014_002_0002.ogg",
                "voice", "assets/voice/ac/a014_002_0002.m4a"),
            _entry("Assets/Sprites/Chara/c1001.png", "icon", "assets/icon/ad/c1001.png"),
        ],
    }
    (tree / "index" / "g0001.json").write_text(json.dumps(index), encoding="utf-8")
    return root


def test_rebuild_splits_voice_and_writes_manifest(tmp_path):
    """语音按前缀出片,清单记录 selector;重建后旧整片不再被引用。"""
    root = _library(tmp_path)
    view = root / "tskx" / "view"
    view.mkdir()
    (view / "voice.json").write_bytes(b'{"old":true}')
    (view / "index.json").write_text(json.dumps({
        "schema": 1, "game": "tskx", "generation": "g0001",
        "shards": [{"kind": "voice", "file": "voice.json", "entries": 3}],
    }), encoding="utf-8")

    stats = rebuild_game(root, "tskx", split_voice=True)

    manifest = json.loads((view / "index.json").read_text(encoding="utf-8"))
    assert manifest["source_asset_version"] == "v1"
    assert [row["file"] for row in manifest["shards"]] == [
        "icon.json", "voice-a014.json",
    ]
    assert manifest["shards"][1]["selector"] == "a014"
    assert manifest["counts"]["kinds"] == {"icon": 1, "voice": 2}
    assert (view / "voice-a014.json").is_file()
    assert not (view / "voice.json").exists()
    assert stats["voiceShards"] == 1
    assert stats["removed"] == ["voice.json"]
    sizes = {path.name: path.stat().st_size for path in view.glob("*.json") if path.name != "index.json"}
    assert stats["largest"] == max(sizes, key=sizes.get)
    assert stats["largestBytes"] == sizes[stats["largest"]]


def test_rebuild_dry_run_does_not_write(tmp_path):
    """dry-run 只统计,不创建 view 目录。"""
    root = _library(tmp_path)
    stats = rebuild_game(root, "tskx", dry_run=True)

    assert stats["dryRun"] is True
    assert stats["shards"] == 2
    assert not (root / "tskx" / "view").exists()


def test_rebuild_library_rejects_unknown_game(tmp_path):
    """清单里没有的游戏要给可读错误,而不是写出一份空分片。"""
    root = _library(tmp_path)
    with pytest.raises(RebuildError, match="没有游戏"):
        rebuild_library(root, ["nope"])


def test_rebuild_library_defaults_to_all_games(tmp_path):
    """省略游戏列表时按清单里的全部游戏重建。"""
    root = _library(tmp_path)
    results = rebuild_library(root, None)
    assert [item["generation"] for item in results] == ["g0001"]
    assert (root / "tskx" / "view" / "index.json").is_file()
