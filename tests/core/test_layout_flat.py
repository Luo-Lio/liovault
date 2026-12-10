"""活树路径定位测试。"""

from core.library import manifest, schema
from core.library.layout import active_index_path, derived_file_path


def _write_manifest(root, *, path="tskx", index="tskx/index/g0005.json"):
    """写入活树或旧代际布局的清单条目。"""
    item = schema.ManifestGame("tskx", "g0005", path, "v1", 0, False, index)
    value = schema.Manifest(schema.SCHEMA, "0.0.1", "2026-11-07T00:00:00Z", [item])
    manifest.write_manifest_atomic(root, value)
    return value


def test_index_alias_points_to_versioned_index(tmp_path):
    """稳定 index.json 别名解析到清单记录的版本化索引。"""
    game_root = tmp_path / "tskx"
    index_path = game_root / "index" / "g0005.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text("{}", encoding="utf-8")
    _write_manifest(tmp_path)

    assert active_index_path(tmp_path, "tskx") == index_path
    assert derived_file_path(tmp_path, "tskx", "index.json") == index_path


def test_story_and_view_resolve_under_game_root(tmp_path):
    """活树中的剧情与观看索引可通过派生路径解析。"""
    game_root = tmp_path / "tskx"
    story = game_root / "story" / "1001001.json"
    view = game_root / "view" / "index.json"
    story.parent.mkdir(parents=True)
    view.parent.mkdir(parents=True)
    story.write_text("story", encoding="utf-8")
    view.write_text("view", encoding="utf-8")
    _write_manifest(tmp_path)

    assert derived_file_path(tmp_path, "tskx", "story/1001001.json") == story
    assert derived_file_path(tmp_path, "tskx", "view/index.json") == view


def test_legacy_generation_layout_still_resolves(tmp_path):
    """旧清单仍把稳定索引别名解析到代际目录。"""
    generation_root = tmp_path / "generations" / "tskx" / "g0005"
    legacy_index = generation_root / "index.json"
    generation_root.mkdir(parents=True)
    legacy_index.write_text("{}", encoding="utf-8")
    _write_manifest(
        tmp_path,
        path="generations/tskx/g0005",
        index="",
    )

    assert derived_file_path(tmp_path, "tskx", "index.json") == legacy_index


def test_active_index_path_rejects_escape(tmp_path):
    """清单里的索引路径不得穿出库根。"""
    (tmp_path / "tskx").mkdir()
    _write_manifest(tmp_path, index="../outside.json")

    try:
        active_index_path(tmp_path, "tskx")
    except ValueError:
        pass
    else:
        raise AssertionError("越界索引路径未被拒绝")
