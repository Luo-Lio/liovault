"""游戏页展示声明(``game.json`` 的 ``page``)的校验用例。

覆盖:合法声明的递归拷贝、``null`` 表示不声明、未声明字段一律拒绝、``present`` 白名单、
命中规则形态、段/桶 id 唯一、``bucket`` 缺 ``match``、颜色与基调、链接协议,以及
``/registry.json`` 里 ``page``/``pageError`` 的两种下发结果。
"""

import json

import pytest

from host.registry import validate_page
from tests.helpers import get

VALID = {
    "title": "星騎士",
    "tagline": "主线、角色与活动剧情。",
    "theme": {"accent": "#8B7BFF", "accentInk": "#0B0A14", "glow": "#2A1F5C", "mood": "dark"},
    "links": [{"label": "官网", "href": "https://example.com"}],
    "sections": [
        {
            "id": "story",
            "label": "剧情",
            "summary": "章节表",
            "present": "chapters",
            "match": {"kinds": ["story"]},
            "buckets": [
                {"id": "main", "label": "主线", "match": {"keyPrefix": "Assets/Adventure/MainScenario/"}},
                # 空前缀是全匹配,必须原样保留(不能被 truthiness 当成缺声明)。
                {"id": "rest", "label": "其余", "match": {"keyPrefix": ""}},
            ],
        },
        {"id": "figures", "label": "图鉴立绘", "present": "gallery",
         "match": {"keyPrefix": "Assets/AssetBundles/Sprites/PictureBook/"}},
        {"id": "extra", "label": "其他素材", "present": "list", "match": {}},
    ],
}


def test_null_page_means_no_declaration():
    """``page: null`` 合法:游戏页退回通用外观,不是配置错误。"""
    assert validate_page(None, "page") == {}


def test_valid_page_round_trips_without_sharing_mutable_state():
    """合法声明必须完整保留,且返回的是副本(调用方改不到源文档)。"""
    parsed = validate_page(VALID, "page")
    assert parsed == VALID
    assert parsed["sections"] is not VALID["sections"]
    assert parsed["sections"][0]["buckets"][1]["match"] == {"keyPrefix": ""}


@pytest.mark.parametrize(
    "page,needle",
    [
        ([], "必须是对象"),
        ({"unknown": 1}, "未声明字段"),
        ({"sections": [{"id": "a", "label": "A", "present": "carousel"}]}, "present"),
        ({"sections": [{"id": "a", "label": "A", "present": "list"},
                       {"id": "a", "label": "B", "present": "list"}]}, "id 重复"),
        ({"sections": [{"id": "a", "label": "A", "present": "list", "match": {"bogus": 1}}]}, "未声明字段"),
        ({"sections": [{"id": "a", "label": "A", "present": "list", "match": {"kinds": []}}]}, "非空数组"),
        ({"sections": [{"id": "a", "label": "A", "present": "list",
                        "buckets": [{"id": "b", "label": "B"}]}]}, "缺少 match"),
        ({"theme": {"accent": "red"}}, "颜色"),
        ({"theme": {"mood": "sepia"}}, "mood"),
        ({"theme": {"accent2": "#000000"}}, "未声明字段"),
        ({"links": [{"label": "l", "href": "javascript:alert(1)"}]}, "http"),
        ({"links": [{"label": "l"}]}, "href"),
        ({"links": [{"label": "l", "href": "https://example.com", "note": "x"}]}, "未声明字段"),
        ({"title": "  "}, "非空"),
    ],
)
def test_invalid_page_is_rejected(page, needle):
    """每一类非法写法都必须显式拒绝(不静默降级、不猜缺省)。"""
    with pytest.raises(ValueError, match=needle):
        validate_page(page, "page")


def test_broken_page_reports_page_error_and_keeps_the_game(host_bad_page):
    """坏 ``page`` 只让游戏页退回通用外观:游戏照常列出,带 ``pageError``。"""
    game = json.loads(get(host_bad_page, "/registry.json").body)["games"][0]
    assert game["name"] == "星騎士" and "gameError" not in game
    assert "page" not in game
    assert "颜色" in game["pageError"]
