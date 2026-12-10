"""主页内容文档(``/home.json``)的字段校验与合成用例。

覆盖:文件缺失(``authored:false``,不是错误)、合法文档、坏 JSON、坏 ``schema``、
未声明字段、超长与超量、重复 id、非 ``http(s)`` 链接,以及 HTTP 路由本身
(可缺、不可缓存、带 ``nosniff``、不进库根白名单)。
"""

import json

import pytest

from host.home import build_home, validate_home
from tests.helpers import get


def test_missing_file_is_not_an_error(tmp_path):
    """没写内容文件是正常状态:``authored:false``、三个空集合、没有 ``error``。"""
    doc = build_home(tmp_path)
    assert doc == {"schema": 1, "authored": False, "announcements": [], "ads": [], "games": {}}


def test_valid_document_round_trips(tmp_path):
    """合法文档必须完整保留;未声明的可选字段不出现在结果里。"""
    (tmp_path / "home.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "announcements": [{"id": "a1", "title": "开张", "body": "藏品库开张。", "date": "2026-10-16"}],
                "ads": [{"id": "x1", "title": "自备位", "body": "这里放自己的东西。", "href": "https://example.com/x"}],
                "games": {"tskx": {"note": "主线全量在库里", "links": [{"label": "官网", "href": "https://example.com"}]}},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    doc = build_home(tmp_path)
    assert doc["authored"] is True and "error" not in doc
    assert doc["announcements"][0]["date"] == "2026-10-16"
    assert doc["ads"][0]["href"] == "https://example.com/x"
    assert doc["games"]["tskx"]["links"][0]["label"] == "官网"


@pytest.mark.parametrize(
    "doc,needle",
    [
        ({"schema": 2}, "schema"),
        ({"unexpected": []}, "未声明字段"),
        ({"announcements": [{"id": "a1", "title": "t"}]}, "body"),
        ({"announcements": [{"id": "a1", "title": "t", "body": "b"}, {"id": "a1", "title": "t", "body": "b"}]}, "重复"),
        ({"ads": [{"id": "x", "title": "t", "body": "b", "href": "javascript:alert(1)"}]}, "http"),
        ({"games": {"tskx": {"links": [{"label": "l", "href": "data:text/html,x"}]}}}, "http"),
        ({"games": {"tskx": {"unknown": 1}}}, "未声明字段"),
        ({"announcements": [{"id": "a1", "title": "t", "body": "b" * 3000}]}, "过长"),
        ({"announcements": [{"id": f"a{i}", "title": "t", "body": "b"} for i in range(101)]}, "最多"),
    ],
)
def test_invalid_fields_are_rejected(doc, needle):
    """每一类非法字段都必须显式拒绝,且报错里点名字段。"""
    with pytest.raises(ValueError, match=needle):
        validate_home(doc, "home.json")


@pytest.mark.parametrize("text", ["{", "[]", "null", "3"])
def test_broken_or_non_object_file_reports_error(tmp_path, text):
    """坏 JSON 与非对象文档:``authored:true`` 且带 ``error``,不得当成"还没写内容"。"""
    (tmp_path / "home.json").write_text(text, encoding="utf-8")
    doc = build_home(tmp_path)
    assert doc["authored"] is True and doc["error"] and doc["announcements"] == []


def test_valid_but_stale_schema_reports_error(tmp_path):
    """``schema`` 不认识:同坏文件处理(显式报告,不静默降级)。"""
    (tmp_path / "home.json").write_text(json.dumps({"schema": 9, "ads": []}), encoding="utf-8")
    assert build_home(tmp_path)["error"]


def test_route_serves_empty_document_and_is_not_the_library_whitelist(host, tmp_library_with_g0001):
    """``/home.json`` 可缺(空文档);内容文件即使放在库根也不走 ``/lib/**`` 白名单。"""
    response = get(host, "/home.json")
    assert response.status == 200
    assert json.loads(response.body)["authored"] is False
    assert get(host, "/lib/home.json").status == 404


def test_route_rebuilds_on_every_request(host, tmp_library_with_g0001):
    """改完 ``home.json`` 下一次请求就必须看到,不需要重启服务。"""
    (tmp_library_with_g0001 / "home.json").write_text(
        json.dumps({"schema": 1, "announcements": [{"id": "a1", "title": "新公告", "body": "改完就能见。"}]},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    doc = json.loads(get(host, "/home.json").body)
    assert doc["authored"] is True and doc["announcements"][0]["title"] == "新公告"
    assert get(host, "/home.json").headers["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in get(host, "/home.json").headers.get("Cache-Control", "")
