"""首页游戏卡片声明(``game.json`` 的 ``catalog``)校验与下发用例。"""

import json

import pytest

from host.registry import build_registry, validate_catalog

VALID_CATALOG = {
    "title": "闪耀星骑士",
    "tagline": "剧情与角色",
    "icon": "app/assets/games/tskx/icon.png",
    "cover": "cover-sk",
    "stats": ["剧情", "角色"],
    "import": True,
    "tag": "限时活动",
    "href": "/tskx/story",
}


def test_null_catalog_returns_full_defaults_without_optional_tag():
    """未声明 catalog 时使用游戏 id 与有效名称生成首页卡片缺省值。"""
    assert validate_catalog(None, "my-game", "游戏名称") == {
        "title": "游戏名称",
        "tagline": "",
        "icon": "app/assets/games/my-game/icon.png",
        "cover": "cover-default",
        "stats": ["剧情", "角色"],
        "import": False,
        "href": "/my-game",
    }


def test_partial_catalog_merges_defaults_and_returns_independent_lists():
    """部分字段覆盖缺省值;返回的 stats 列表不与源数据共享。"""
    source = {"tagline": "", "stats": ["故事", "人物"]}
    parsed = validate_catalog(source, "demo", "Demo")
    assert parsed == {
        "title": "Demo",
        "tagline": "",
        "icon": "app/assets/games/demo/icon.png",
        "cover": "cover-default",
        "stats": ["故事", "人物"],
        "import": False,
        "href": "/demo",
    }
    parsed["stats"].append("额外")
    assert source["stats"] == ["故事", "人物"]


def test_all_catalog_fields_accept_valid_values():
    """所有可配置字段都能合法覆盖;空 tagline 合法,可选 tag 原样保留。"""
    values = dict(VALID_CATALOG, tagline="", cover="cover-")
    assert validate_catalog(values, "tskx", "原名称") == values


@pytest.mark.parametrize(
    "catalog,field",
    [
        ([], "catalog"),
        ({"other": "x"}, "catalog"),
        ({"title": ""}, "catalog.title"),
        ({"title": None}, "catalog.title"),
        ({"tagline": None}, "catalog.tagline"),
        ({"icon": 1}, "catalog.icon"),
        ({"cover": 1}, "catalog.cover"),
        ({"stats": "剧情"}, "catalog.stats"),
        ({"import": 1}, "catalog.import"),
        ({"tag": ""}, "catalog.tag"),
        ({"href": 1}, "catalog.href"),
    ],
)
def test_unknown_fields_and_invalid_types_report_field_path(catalog, field):
    """未知字段及字段类型错误均拒绝,并指出出错字段路径。"""
    with pytest.raises(ValueError, match=field.replace("[", r"\[").replace("]", r"\]")):
        validate_catalog(catalog, "demo", "Demo")


@pytest.mark.parametrize(
    "icon",
    [
        "assets/games/demo/icon.png",
        "/app/assets/games/demo/icon.png",
        "https://example.com/icon.png",
        "app/assets/games/../icon.png",
        "app/assets/games/demo/\x7ficon.png",
    ],
)
def test_invalid_icon_path_is_rejected(icon):
    """图标必须是无控制字符、无穿越片段的 app/assets/ 同源路径。"""
    with pytest.raises(ValueError, match=r"catalog\.icon"):
        validate_catalog({"icon": icon}, "demo", "Demo")


@pytest.mark.parametrize("cover", ["Cover-sk", "_cover", "-cover", "cover_sk", "cover.sk"])
def test_invalid_cover_class_is_rejected(cover):
    """封面只能使用约定格式的 CSS class。"""
    with pytest.raises(ValueError, match=r"catalog\.cover"):
        validate_catalog({"cover": cover}, "demo", "Demo")


@pytest.mark.parametrize("href", ["tskx", "//example.com", "https://example.com", "/Aoharu", "/a.b", "/a\n"])
def test_invalid_href_is_rejected(href):
    """页面路径只接受约定格式的同源绝对路径。"""
    with pytest.raises(ValueError, match=r"catalog\.href"):
        validate_catalog({"href": href}, "demo", "Demo")


@pytest.mark.parametrize(
    "stats",
    [[], ["剧情"], ["剧情", "角色", "语音"], ["", "角色"], ["剧情", "  "], ["剧情", None]],
)
def test_stats_must_contain_exactly_two_nonempty_strings(stats):
    """stats 的数组长度固定为二,每项都必须是非空文本。"""
    with pytest.raises(ValueError, match=r"catalog\.stats"):
        validate_catalog({"stats": stats}, "demo", "Demo")


def _registry_for_game(tmp_path, game_id, metadata):
    """在临时 games 目录写一份元数据并构造注册文档。"""
    games_root = tmp_path / "games"
    game_dir = games_root / game_id
    game_dir.mkdir(parents=True)
    (game_dir / "game.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    return build_registry(games_root, tmp_path / "library")


def test_invalid_catalog_reports_error_and_keeps_game_and_other_fields(tmp_path):
    """坏 catalog 不影响游戏名称与 page,且条目仍带完整缺省 catalog。"""
    registry = _registry_for_game(
        tmp_path,
        "sample",
        {
            "schema": 1,
            "name": "样例游戏",
            "page": {"title": "独立页"},
            "catalog": {"icon": "https://example.com/icon.png"},
        },
    )
    game = registry["games"][0]
    assert game["id"] == "sample"
    assert game["name"] == "样例游戏"
    assert game["page"] == {"title": "独立页"}
    assert game["catalog"] == validate_catalog(None, "sample", "样例游戏")
    assert "catalog.icon" in game["catalogError"]
    assert "gameError" not in game
    assert "pageError" not in game


def test_name_and_page_errors_do_not_hide_valid_catalog_or_other_fields(tmp_path):
    """名称错误仍解析 page 与显式 catalog;page 错误仍保留名称与 catalog。"""
    bad_name = _registry_for_game(
        tmp_path / "bad-name",
        "sample",
        {"schema": 1, "name": "", "page": {"title": "独立页"}, "catalog": {"title": "首页名"}},
    )["games"][0]
    assert bad_name["name"] == "sample"
    assert "gameError" in bad_name
    assert bad_name["page"] == {"title": "独立页"}
    assert bad_name["catalog"]["title"] == "首页名"
    assert "catalogError" not in bad_name

    bad_page = _registry_for_game(
        tmp_path / "bad-page",
        "sample",
        {"schema": 1, "name": "样例游戏", "page": {"unknown": True}, "catalog": VALID_CATALOG},
    )["games"][0]
    assert bad_page["name"] == "样例游戏"
    assert "pageError" in bad_page and "page" not in bad_page
    assert bad_page["catalog"] == VALID_CATALOG
    assert "catalogError" not in bad_page
