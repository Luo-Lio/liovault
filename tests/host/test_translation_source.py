"""翻译源取回、缓存与 API 路由用例（不联网）。"""

import hashlib
import json
import time
import urllib.error
import urllib.parse

import pytest

from host.server import LibraryHost
from host.translation_source import (
    TranslationSourceError,
    TranslationSourceService,
    validate_source_url,
)
from tests.helpers import get, post

SOURCE = "https://translation.lolida.best/download/tsk/tsk_name/zh_Hant/?format=json"
DOTABYSS_SOURCE = (
    "https://cdn.jsdelivr.net/gh/liuyuns2/Dot-abyess-Lienchu-version@main/"
    "dotabyss-translation-client-version-s88037zz/static/zh_Hant.json"
)


class _Headers(dict):
    """大小写不敏感的极简响应头。"""

    def get(self, key, default=None):
        for name, value in self.items():
            if name.lower() == key.lower():
                return value
        return default


class _Response:
    """满足 ``with ... as response`` 协议的最小响应替身。"""

    def __init__(self, payload: bytes, *, url: str = SOURCE, headers=None):
        self._payload = payload
        self._url = url
        self.headers = _Headers(headers or {})

    def read(self, size=-1):
        return self._payload if size < 0 else self._payload[:size]

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    """记录请求并依次返回预置结果（响应或异常）。"""

    def __init__(self, *results):
        self.results = list(results)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _service(tmp_path, opener, **kwargs):
    return TranslationSourceService(data_root=tmp_path, opener=opener, **kwargs)


def _wait_for_refresh(service, opener, expected_requests):
    key = hashlib.sha256(SOURCE.encode("utf-8")).hexdigest()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if len(opener.requests) >= expected_requests and key not in service._refreshing:
            return
        time.sleep(0.01)
    assert len(opener.requests) >= expected_requests
    assert key not in service._refreshing


def test_fetch_returns_dictionary_and_reuses_cache(tmp_path):
    opener = _Opener(_Response(json.dumps({"日文": "中文"}).encode("utf-8")))
    service = _service(tmp_path, opener)

    assert service.fetch(SOURCE) == {"日文": "中文"}
    assert service.fetch(SOURCE) == {"日文": "中文"}
    assert len(opener.requests) == 1
    assert any(service.cache_dir.iterdir())


def test_refresh_sends_conditional_headers_and_accepts_304(tmp_path):
    opener = _Opener(
        _Response(
            json.dumps({"日文": "中文"}).encode("utf-8"),
            headers={"ETag": '"abc"', "Last-Modified": "Mon, 01 Dec 2026 00:00:00 GMT"},
        ),
        urllib.error.HTTPError(SOURCE, 304, "Not Modified", _Headers(), None),
    )
    service = _service(tmp_path, opener)

    service.fetch(SOURCE)
    assert service.fetch(SOURCE, refresh=True) == {"日文": "中文"}
    second = opener.requests[1]
    assert second.get_header("If-none-match") == '"abc"'
    assert second.get_header("If-modified-since") == "Mon, 01 Dec 2026 00:00:00 GMT"


def test_expired_cache_returns_immediately_and_refreshes_conditionally(tmp_path):
    now = [1000.0]
    opener = _Opener(
        _Response(json.dumps({"a": "b"}).encode("utf-8"), headers={"ETag": '"v1"'}),
        urllib.error.HTTPError(SOURCE, 304, "Not Modified", _Headers(), None),
    )
    service = _service(tmp_path, opener, ttl=10, clock=lambda: now[0])

    service.fetch(SOURCE)
    now[0] += 11
    assert service.fetch(SOURCE) == {"a": "b"}
    _wait_for_refresh(service, opener, 2)
    assert len(opener.requests) == 2
    assert opener.requests[1].get_header("If-none-match") == '"v1"'
    assert service.fetch(SOURCE) == {"a": "b"}
    assert len(opener.requests) == 2


def test_expired_cache_survives_background_network_failure(tmp_path):
    now = [1000.0]
    opener = _Opener(
        _Response(json.dumps({"a": "b"}).encode("utf-8"), headers={"ETag": '"v1"'}),
        urllib.error.URLError("offline"),
    )
    service = _service(tmp_path, opener, ttl=10, clock=lambda: now[0])

    assert service.fetch(SOURCE) == {"a": "b"}
    now[0] += 11
    assert service.fetch(SOURCE) == {"a": "b"}
    _wait_for_refresh(service, opener, 2)
    assert len(opener.requests) == 2
    key = hashlib.sha256(SOURCE.encode("utf-8")).hexdigest()
    assert service._read_cache(key)[0] == {"a": "b"}


def test_manual_refresh_reports_network_failure_with_cached_content(tmp_path):
    opener = _Opener(
        _Response(json.dumps({"a": "b"}).encode("utf-8")),
        urllib.error.URLError("offline"),
    )
    service = _service(tmp_path, opener)

    assert service.fetch(SOURCE) == {"a": "b"}
    with pytest.raises(TranslationSourceError, match="读取失败"):
        service.fetch(SOURCE, refresh=True)
    assert len(opener.requests) == 2


def test_hans_converts_values_only(tmp_path):
    opener = _Opener(_Response(json.dumps({"日文": "瑪姆"}).encode("utf-8")))
    service = _service(tmp_path, opener, simplify=lambda text: text.replace("瑪", "玛"))

    assert service.fetch(SOURCE, variant="hans") == {"日文": "玛姆"}
    # 原样繁中仍走同一份缓存，键和值都不变。
    assert service.fetch(SOURCE) == {"日文": "瑪姆"}
    assert len(opener.requests) == 1


def test_nested_document_is_cached_and_readable_at_each_level(tmp_path):
    document = {"剧情": {"章节": {"原文台词": "繁体译文"}}}
    opener = _Opener(_Response(json.dumps(document).encode("utf-8")))
    service = _service(tmp_path, opener)

    assert service.fetch(SOURCE) == document
    cached = service.fetch(SOURCE)
    assert cached["剧情"]["章节"]["原文台词"] == "繁体译文"
    assert len(opener.requests) == 1


@pytest.mark.parametrize(
    "document",
    [
        {"表": {"字段": ["数组不是译文"]}},
        {"表": {"字段": 42}},
        {"表": {"字段": True}},
        {"表": {"字段": None}},
    ],
)
def test_rejects_nested_non_string_leaves(tmp_path, document):
    payload = json.dumps(document).encode("utf-8")
    service = _service(tmp_path, _Opener(_Response(payload)))

    with pytest.raises(TranslationSourceError, match="原文到译文的字符串映射"):
        service.fetch(SOURCE)


def test_hans_recursively_converts_nested_values_without_changing_keys(tmp_path):
    document = {
        "游戏原文键": {
            "字段原文": {
                "台词原文": "瑪姆",
                "标题原文": "與菲歐娜",
            }
        }
    }
    calls = []

    def simplify(text):
        calls.append(text)
        return text.replace("瑪", "玛").replace("與", "与").replace("歐", "欧")

    service = _service(
        tmp_path,
        _Opener(_Response(json.dumps(document).encode("utf-8"))),
        simplify=simplify,
    )

    converted = service.fetch(SOURCE, variant="hans")
    assert converted == {
        "游戏原文键": {
            "字段原文": {
                "台词原文": "玛姆",
                "标题原文": "与菲欧娜",
            }
        }
    }
    assert list(converted) == list(document)
    assert list(converted["游戏原文键"]) == list(document["游戏原文键"])
    assert list(converted["游戏原文键"]["字段原文"]) == list(
        document["游戏原文键"]["字段原文"]
    )
    assert calls == ["瑪姆", "與菲歐娜"]


def test_hans_conversion_cache_hits_and_invalidates_when_source_meta_changes(tmp_path):
    calls = []

    def simplify(text):
        calls.append(text)
        return text.replace("瑪", "玛")

    opener = _Opener(
        _Response(
            json.dumps({"日文": "瑪姆"}).encode("utf-8"),
            headers={"ETag": '"v1"'},
        )
    )
    service = _service(tmp_path, opener, simplify=simplify)

    assert service.fetch(SOURCE, variant="hans") == {"日文": "玛姆"}
    assert service.fetch(SOURCE, variant="hans") == {"日文": "玛姆"}
    assert calls == ["瑪姆"]
    assert len(opener.requests) == 1

    key = hashlib.sha256(SOURCE.encode("utf-8")).hexdigest()
    meta_path = service._meta_path(key)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["fetchedAt"] += 1
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert service.fetch(SOURCE, variant="hans") == {"日文": "玛姆"}
    assert calls == ["瑪姆", "瑪姆"]
    assert len(opener.requests) == 1


def test_hans_uses_opencc_when_installed(tmp_path):
    pytest.importorskip("opencc")
    opener = _Opener(_Response(json.dumps({"日文": "瑪姆與菲歐娜"}).encode("utf-8")))
    service = _service(tmp_path, opener)

    assert service.fetch(SOURCE, variant="hans") == {"日文": "玛姆与菲欧娜"}


def test_invalid_variant_is_rejected_before_network(tmp_path):
    opener = _Opener()
    service = _service(tmp_path, opener)
    with pytest.raises(ValueError):
        service.fetch(SOURCE, variant="zh-hans")
    assert opener.requests == []


def test_missing_simplifier_is_reported(tmp_path):
    def unavailable(_text):
        raise TranslationSourceError("未安装简体转换依赖 opencc-python-reimplemented")

    service = _service(
        tmp_path,
        _Opener(_Response(json.dumps({"日文": "瑪姆"}).encode("utf-8"))),
        simplify=unavailable,
    )
    with pytest.raises(TranslationSourceError, match="未安装简体转换依赖"):
        service.fetch(SOURCE, variant="hans")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://translation.lolida.best/download/tsk/x/zh_Hant/",
        "https://evil.example/download/tsk/x/zh_Hant/",
        "https://user:pass@translation.lolida.best/download/tsk/x/zh_Hant/",
        "https://translation.lolida.best:8443/download/tsk/x/zh_Hant/",
        "https://translation.lolida.best/api/secret",
    ],
)
def test_rejects_untrusted_urls_without_network(tmp_path, url):
    opener = _Opener()
    service = _service(tmp_path, opener)
    with pytest.raises(ValueError):
        service.fetch(url)
    assert opener.requests == []


def test_validate_source_url_accepts_weblate_download():
    assert validate_source_url(f"  {SOURCE}  ") == SOURCE


def test_validate_source_url_accepts_dotabyss_jsdelivr_document():
    assert validate_source_url(DOTABYSS_SOURCE) == DOTABYSS_SOURCE


def test_validate_source_url_rejects_other_jsdelivr_repository_path():
    with pytest.raises(ValueError, match="路径不在允许范围"):
        validate_source_url("https://cdn.jsdelivr.net/gh/other/repository/file.json")


def test_rejects_redirect_to_unallowed_path_on_allowed_host(tmp_path):
    service = _service(
        tmp_path,
        _Opener(
            _Response(
                b"{}",
                url="https://cdn.jsdelivr.net/gh/other/repository/file.json",
            )
        ),
    )
    with pytest.raises(TranslationSourceError, match=r"重定向.*路径不在允许范围"):
        service.fetch(SOURCE)


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        json.dumps({"a": 1}).encode("utf-8"),
    ],
)
def test_rejects_invalid_documents(tmp_path, payload):
    service = _service(tmp_path, _Opener(_Response(payload)))
    with pytest.raises(TranslationSourceError):
        service.fetch(SOURCE)


def test_rejects_redirect_outside_allowlist(tmp_path):
    service = _service(
        tmp_path,
        _Opener(_Response(b"{}", url="https://evil.example/download/x")),
    )
    with pytest.raises(TranslationSourceError, match="重定向"):
        service.fetch(SOURCE)


def test_rejects_oversized_response(tmp_path, monkeypatch):
    import host.translation_source as module

    monkeypatch.setattr(module, "MAX_TRANSLATION_BYTES", 8)
    service = _service(tmp_path, _Opener(_Response(b'{"a":"' + b"b" * 20 + b'"}')))
    with pytest.raises(TranslationSourceError, match="大小上限"):
        service.fetch(SOURCE)


def test_network_failure_is_reported_not_swallowed(tmp_path):
    service = _service(tmp_path, _Opener(urllib.error.URLError("boom")))
    with pytest.raises(TranslationSourceError, match="读取失败"):
        service.fetch(SOURCE)


@pytest.fixture
def translation_host(tmp_path, repo_root):
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        allowed_games=set(),
    )
    host.translation_source = TranslationSourceService(
        data_root=tmp_path,
        opener=_Opener(_Response(json.dumps({"原文": "譯文"}).encode("utf-8"))),
        simplify=lambda text: text.replace("譯", "译"),
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


def test_api_returns_translation(translation_host):
    path = "/api/translations/fetch?url=" + urllib.parse.quote(SOURCE, safe="")
    response = get(translation_host, path)
    assert response.status == 200
    assert json.loads(response.body) == {"原文": "譯文"}


def test_api_converts_to_simplified(translation_host):
    path = (
        "/api/translations/fetch?variant=hans&url="
        + urllib.parse.quote(SOURCE, safe="")
    )
    response = get(translation_host, path)
    assert response.status == 200
    assert json.loads(response.body) == {"原文": "译文"}


def test_api_rejects_unknown_variant(translation_host):
    path = (
        "/api/translations/fetch?variant=zh-hans&url="
        + urllib.parse.quote(SOURCE, safe="")
    )
    assert get(translation_host, path).status == 400


def test_api_rejects_missing_url_and_wrong_method(translation_host):
    assert get(translation_host, "/api/translations/fetch").status == 400
    path = "/api/translations/fetch?url=" + urllib.parse.quote(SOURCE, safe="")
    assert post(translation_host, path, {}).status == 405


def test_api_without_service_is_503(tmp_path, repo_root):
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        allowed_games=set(),
    )
    host.start()
    try:
        path = "/api/translations/fetch?url=" + urllib.parse.quote(SOURCE, safe="")
        assert get(host, path).status == 503
    finally:
        host.stop()


def test_api_upstream_failure_is_502(tmp_path, repo_root):
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        allowed_games=set(),
    )
    host.translation_source = TranslationSourceService(
        data_root=tmp_path,
        opener=_Opener(urllib.error.URLError("boom")),
    )
    host.start()
    try:
        path = "/api/translations/fetch?url=" + urllib.parse.quote(SOURCE, safe="")
        assert get(host, path).status == 502
    finally:
        host.stop()
