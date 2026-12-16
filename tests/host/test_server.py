"""只读观看服务的路由与安全用例。

覆盖:库根白名单(三个具体前缀)、点开头路径与穿越(含 ``%2e%2e``)、无目录列表、
``nosniff``、按路径 CSP、Host 校验、写方法 405、``/config.json`` 不可缓存且无 CORS、
空库不 500、``schema`` 不兼容报 ``libraryError``、``game.json`` 缺失给 ``gameError``;
以及单段 ``Range``(206/416/忽略)、JSON gzip、``generations/**`` 长缓存。
"""

import gzip
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from core.library import manifest
from host.server import LibraryHost, _RequestHandler
from tests.helpers import get, raw, raw_get


def test_lib_whitelist_is_manifest_generations_and_derived(host, tmp_library_with_g0001):
    """白名单内的三条路径必须可读。"""
    legacy_generation = tmp_library_with_g0001 / "generations" / "tskx" / "g0001"
    legacy_generation.mkdir(parents=True)
    (legacy_generation / "index.json").write_text("{}", encoding="utf-8")
    derived = tmp_library_with_g0001 / "derived" / "tskx" / "book.json"
    derived.parent.mkdir(parents=True, exist_ok=True)
    derived.write_text('{"schema":1}', encoding="utf-8")
    assert get(host, "/lib/manifest.json").status == 200
    assert get(host, "/lib/generations/tskx/g0001/index.json").status == 200
    assert get(host, "/lib/derived/tskx/book.json").status == 200


def test_library_root_files_outside_the_whitelist_are_not_served(host, tmp_library_with_g0001):
    """白名单是三个具体前缀,不是整个库根。"""
    (tmp_library_with_g0001 / "notes.txt").write_text("secret", encoding="utf-8")
    assert get(host, "/lib/notes.txt").status == 404
    assert get(host, "/lib/manifest.json.tmp").status == 404
    assert get(host, "/lib/derived/../notes.txt").status == 404


def test_game_tree_overrides_are_served(host, tmp_library_with_g0001):
    """``<game>/overrides/**`` 公开:第♥話副标题快照从这里读。"""
    override = tmp_library_with_g0001 / "tskx" / "overrides" / "story-titles.json"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text('{"schema":1,"titles":{}}', encoding="utf-8")
    response = get(host, "/lib/tskx/overrides/story-titles.json")
    assert response.status == 200
    assert json.loads(response.body.decode("utf-8")) == {"schema": 1, "titles": {}}
    hidden = tmp_library_with_g0001 / "tskx" / "overrides" / ".secret"
    hidden.write_text("x", encoding="utf-8")
    assert get(host, "/lib/tskx/overrides/.secret").status == 404


def test_staging_dotfiles_and_traversal_not_served(host):
    """``.staging``、点开头的路径与路径穿越(含 ``%2e%2e``)一律 404。"""
    for path in (
        "/lib/.staging/x",
        "/lib/.staging",
        "/lib/generations/.hidden",
        "/lib/tskx/.hidden",
        "/lib/tskx/../manifest.json",
        "/lib/../server-notes.md",
        "/lib/%2e%2e/server-notes.md",
    ):
        assert get(host, path).status == 404


def test_no_directory_listing(host):
    """目录请求不返回列表(既不列名也不生成链接)。"""
    body = get(host, "/lib/generations/tskx/").body
    assert b"g0001" not in body and b"<a href" not in body


def test_all_responses_have_nosniff(host):
    """库内数据响应必须带 ``nosniff``。"""
    assert (
        get(host, "/lib/tskx/index/g0001.json").headers["X-Content-Type-Options"]
        == "nosniff"
    )


def test_csp_differs_by_path(host):
    """按路径下发 CSP:观看层页带 ``frame-ancestors 'none'``,库内数据不是 HTML。"""
    assert "frame-ancestors 'none'" in get(host, "/").headers["Content-Security-Policy"]
    assert (
        "text/html"
        not in get(host, "/lib/tskx/index/g0001.json").headers["Content-Type"]
    )


def test_viewer_static_is_served_with_active_types(host):
    """观看层静态文件走 viewer_mime(``text/javascript`` 等可执行类型允许)。"""
    response = get(host, "/app/core/config.js")
    assert response.status == 200
    assert response.headers["Content-Type"] == "text/javascript"










def test_external_vendor_root_is_served_separately(tmp_path, repo_root):
    """本机 vendor 位于发布根同级时仍可通过 ``/vendor`` 提供。"""
    vendor_root = tmp_path / "vendor"
    spine = vendor_root / "spine" / "spine-webgl.js"
    spine.parent.mkdir(parents=True)
    spine.write_text("window.spine = {};", encoding="utf-8")
    server = LibraryHost(
        tmp_path / "library",
        repo_root / "viewer",
        games_root=repo_root / "games",
        vendor_root=vendor_root,
    )
    server.start()
    try:
        response = get(server, "/vendor/spine/spine-webgl.js")
        assert response.status == 200
        assert response.body == b"window.spine = {};"
    finally:
        server.stop()


def _minimal_plugin_seed(root: Path) -> None:
    """在插件根写一份可发布的最小快照（嵌套在 Python 包目录内）。"""
    seed_root = root / "tskx" / "seed"
    asset = b"png-bytes"
    asset_path = "assets/icon/ab/cd.png"
    index = {
        "schema": 1,
        "game": "tskx",
        "generation": "g0007",
        "source": {"asset_version": "v1", "catalog_hash": "hash"},
        "entries": [
            {
                "key": "Assets/Icon/chara_1_2_1.png",
                "kind": "icon",
                "group": "1",
                "tags": [],
                "files": [
                    {
                        "path": asset_path,
                        "role": "texture",
                        "bytes": len(asset),
                        "sha256": hashlib.sha256(asset).hexdigest(),
                    }
                ],
                "source_bundles": [],
                "depends_on": [],
                "complete": True,
                "ext": {},
            }
        ],
    }
    index_data = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    derived = b'{"schema":1,"game":"tskx"}'
    (seed_root / "assets" / "icon" / "ab").mkdir(parents=True)
    (seed_root / "derived").mkdir()
    (seed_root / "index.json").write_bytes(index_data)
    (seed_root / "derived" / "book.json").write_bytes(derived)
    (seed_root / "assets" / "icon" / "ab" / "cd.png").write_bytes(asset)
    descriptor = {
        "schema": 1,
        "game": "tskx",
        "generation": "g0007",
        "source": {"asset_version": "v1", "catalog_hash": "hash"},
        "index": "index.json",
        "entry_count": 1,
        "files": [
            {"path": "index.json", "bytes": len(index_data), "sha256": hashlib.sha256(index_data).hexdigest()},
            {"path": "derived/book.json", "bytes": len(derived), "sha256": hashlib.sha256(derived).hexdigest()},
            {"path": asset_path, "bytes": len(asset), "sha256": hashlib.sha256(asset).hexdigest()},
        ],
    }
    (seed_root / "seed.json").write_text(json.dumps(descriptor), encoding="utf-8")


def test_publish_plugin_seed_finds_nested_package_directory(tmp_path, repo_root):
    """安装包把 seed 放在 Python 包目录内；安装接口要能找到并发布。"""
    plugin_root = tmp_path / "plugins" / "tskx"
    _minimal_plugin_seed(plugin_root)

    class _Plugin:
        id = "tskx"
        root = plugin_root

    class _Plugins:
        def get(self, plugin_id):
            return _Plugin() if plugin_id == "tskx" else None

    library = tmp_path / "library"
    host = LibraryHost(
        library,
        repo_root / "viewer",
        games_root=tmp_path / "games",
        plugins=_Plugins(),
    )

    result = host.publish_plugin_seed("tskx")

    assert result["status"] == "published"
    assert result["generation"] == "g0007"
    pointer = manifest.read_manifest(library).games[0]
    assert (pointer.id, pointer.metadata, pointer.complete) == ("tskx", True, False)
    assert (library / "tskx" / "derived" / "book.json").is_file()
    assert (library / "tskx" / "assets" / "icon" / "ab" / "cd.png").read_bytes() == b"png-bytes"


def test_plugin_viewer_root_is_preferred_over_main_viewer(host, tmp_path):
    """插件自带的游戏页目录优先于主观看层。"""
    viewer = tmp_path / "plugin-viewer"
    page = viewer / "app" / "games" / "demo" / "index.html"
    page.parent.mkdir(parents=True)
    page.write_text("<main>plugin page</main>", encoding="utf-8")

    class _Plugins:
        def viewer_for(self, game_id):
            return viewer if game_id == "demo" else None

    host.plugins = _Plugins()
    host.allowed_games = frozenset({"demo"})
    response = get(host, "/app/games/demo/index.html")
    assert response.status == 200
    assert response.body == b"<main>plugin page</main>"
    assert get(host, "/demo").status == 302






def test_plugin_brand_assets_are_served_from_plugin_viewer(host, tmp_path):
    """品牌图随插件观看层提供，主程序不再保存游戏专属素材。"""
    viewer = tmp_path / "plugin-viewer"
    icon = viewer / "app" / "assets" / "games" / "demo" / "icon.png"
    icon.parent.mkdir(parents=True)
    icon.write_bytes(b"\x89PNG\r\n\x1a\nplugin-brand")

    class _Plugins:
        def viewer_for(self, game_id):
            return viewer if game_id == "demo" else None

    host.plugins = _Plugins()
    host.allowed_games = frozenset({"demo"})
    response = get(host, "/app/assets/games/demo/icon.png")
    assert response.status == 200
    assert response.body == icon.read_bytes()
    assert response.headers["Content-Type"] == "image/png"
    assert get(host, "/app/assets/games/other/icon.png").status == 404


def test_game_page_alias_preserves_query_on_redirect(host):
    host.allowed_games = frozenset({"tskx"})
    response = get(host, "/tskx?layout-preview=1")
    assert response.status == 302
    assert response.headers["Location"] == "/app/games/tskx/index.html?layout-preview=1"




def test_unregistered_game_alias_is_not_a_page(host, monkeypatch):
    """未允许的游戏别名不进入页面白名单,局域网请求仍返回 401。"""
    host.allowed_games = frozenset({"newgame"})
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)

    assert get(host, "/other").status == 401


def test_library_files_are_never_active_content(host, tmp_library_with_g0001):
    """库内 ``.html`` 即使存在也必须降级(端到端证明两套策略没被合并)。"""
    generation = tmp_library_with_g0001 / "generations" / "tskx" / "g0001"
    generation.mkdir(parents=True)
    (generation / "evil.html").write_bytes(b"<script>alert(1)</script>")
    response = get(host, "/lib/generations/tskx/g0001/evil.html")
    assert response.status == 200
    assert response.headers["Content-Type"] == "text/plain; charset=utf-8"


def test_host_header_validation(host):
    """外来 Host 头一律 403(防 DNS rebinding)。"""
    assert raw_get(host, "/", host_header="evil.example").status == 403


def test_write_methods_rejected(host):
    """非 GET/HEAD 打已登记路径 → 405。"""
    assert raw(host, "POST", "/lib/manifest.json", b"{}", {}).status == 405


def test_unregistered_path_on_write_method_is_404(host):
    """未登记路径即使带写方法也是 404(只读服务没有任何写端点)。"""
    assert raw(host, "POST", "/api/tasks", b"{}", {}).status == 404


def test_head_returns_headers_without_body(host):
    """HEAD 与 GET 同头(含 ``Content-Length``),但不带正文。"""
    response = raw(host, "HEAD", "/lib/manifest.json", b"", {})
    assert response.status == 200
    assert int(response.headers["Content-Length"]) > 0
    assert response.body == b""


def test_viewer_root_traversal_not_served(host):
    """观看层静态文件同样受根目录约束(``..`` 与 ``%2e%2e`` 都拒绝)。"""
    for path in (
        "/app/../index.html",
        "/app/%2e%2e/index.html",
        "/app/../../server-notes.md",
        "/vendor/../server-notes.md",
        "/vendor/spine/spine-webgl.js",
    ):
        assert get(host, path).status == 404


def test_config_json_is_not_cacheable_and_has_no_cors(host):
    """``/config.json`` 携带令牌:不可缓存,且**不设任何 CORS 响应头**。"""
    response = get(host, "/config.json")
    assert response.headers["Cache-Control"] == "no-store, no-cache"
    assert response.headers["Pragma"] == "no-cache"
    assert "Access-Control-Allow-Origin" not in response.headers


def test_config_json_shape_has_no_wizard_field(host):
    """向导退役后 ``/config.json`` 不再有 ``wizard`` 字段。"""
    doc = json.loads(get(host, "/config.json").body)
    assert doc["schema"] == 1
    assert doc["libraryRoot"] == "/lib"
    assert "wizard" not in doc


def test_registry_is_rebuilt_on_every_request(host, tmp_library_with_g0001):
    """``/registry.json`` 每次请求重建:指针一改,下一次请求必须看到新代际。"""
    before = json.loads(get(host, "/registry.json").body)
    manifest_path = tmp_library_with_g0001 / "manifest.json"
    doc = json.loads(manifest_path.read_text(encoding="utf-8"))
    doc["games"][0]["generation"] = "g0002"
    manifest_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    after = json.loads(get(host, "/registry.json").body)
    assert before["installed"]["tskx"]["generation"] == "g0001"
    assert after["installed"]["tskx"]["generation"] == "g0002"


def test_missing_manifest_serves_empty_installed_not_500(host_empty):
    """空库是正常状态:``installed`` 为 ``{}``,不是 500、也不是 libraryError。"""
    doc = json.loads(get(host_empty, "/registry.json").body)
    assert doc["installed"] == {}
    assert "libraryError" not in doc


def test_schema_incompatible_manifest_reported_not_treated_as_empty(host_bad_schema):
    """库格式不兼容必须显式报告(不得伪装成空库)。"""
    assert "schema" in json.loads(get(host_bad_schema, "/registry.json").body)["libraryError"]


def test_game_meta_missing_gets_game_error(host_missing_game_meta):
    """``game.json`` 缺失:该游戏仍出现在列表里,带 ``gameError`` 且 ``name = id``。"""
    game = json.loads(get(host_missing_game_meta, "/registry.json").body)["games"][0]
    assert game["name"] == game["id"] and game["gameError"]


# --- Range 流式、gzip 压缩与缓存头 ---------------------------------
#
# 夹具的代际里没有大文件,这些用例直接往已发布的 g0001 写已知字节;
# 路由按路径解析,不在 index.json 里的文件同样能命中(test_library_files… 同口径)。


def _blob_bytes(size: int = 1024) -> bytes:
    """生成一段确定性的二进制(0..255 循环),供 Range 用例断言切片。"""
    return bytes(range(256)) * (size // 256)


def _write_blob(host, tmp_library_with_g0001, name: str = "blob.bin") -> bytes:
    """往已激活代际写一个已知内容的文件并返回其字节。"""
    data = _blob_bytes()
    generation = tmp_library_with_g0001 / "generations" / "tskx" / "g0001"
    generation.mkdir(parents=True, exist_ok=True)
    (generation / name).write_bytes(data)
    return data


def test_range_slice_returns_206_with_requested_bytes(host, tmp_library_with_g0001):
    """单段 ``bytes=start-end`` 返回 206 + Content-Range,正文只有该切片。"""
    data = _write_blob(host, tmp_library_with_g0001)
    response = raw(host, "GET", "/lib/generations/tskx/g0001/blob.bin", headers={"Range": "bytes=2-5"})
    assert response.status == 206
    assert response.headers["Content-Range"] == f"bytes 2-5/{len(data)}"
    assert response.body == data[2:6]


def test_range_suffix_and_open_ended_forms(host, tmp_library_with_g0001):
    """``bytes=-N`` 取末尾 N 字节,``bytes=start-`` 取到文件末尾。"""
    data = _write_blob(host, tmp_library_with_g0001)
    url = "/lib/generations/tskx/g0001/blob.bin"
    suffix = raw(host, "GET", url, headers={"Range": "bytes=-10"})
    assert suffix.status == 206
    assert suffix.headers["Content-Range"] == f"bytes 1014-1023/{len(data)}"
    assert suffix.body == data[-10:]
    open_ended = raw(host, "GET", url, headers={"Range": "bytes=1000-"})
    assert open_ended.status == 206
    assert open_ended.body == data[1000:]


def test_range_beyond_size_returns_416(host, tmp_library_with_g0001):
    """起点越过文件末尾:416 + ``Content-Range: bytes */size``,不返回正文。"""
    _write_blob(host, tmp_library_with_g0001)
    response = raw(host, "GET", "/lib/generations/tskx/g0001/blob.bin", headers={"Range": "bytes=2000-"})
    assert response.status == 416
    assert response.headers["Content-Range"] == "bytes */1024"
    assert b"416" in response.body


def test_unrecognized_and_malformed_ranges_serve_full_body(host, tmp_library_with_g0001):
    """未知单位、多段范围与畸形范围按 RFC 7233 忽略:200 + 整档。"""
    data = _write_blob(host, tmp_library_with_g0001)
    url = "/lib/generations/tskx/g0001/blob.bin"
    for header in ("items=0-5", "bytes=0-1,5-9", "bytes=abc", "bytes=5-2", "bytes=-"):
        response = raw(host, "GET", url, headers={"Range": header})
        assert response.status == 200, header
        assert response.body == data, header


def test_head_with_range_reports_slice_length_without_body(host, tmp_library_with_g0001):
    """HEAD + Range:与 GET 同头(含 Content-Range),Content-Length 为切片长度,无正文。"""
    _write_blob(host, tmp_library_with_g0001)
    response = raw(host, "HEAD", "/lib/generations/tskx/g0001/blob.bin", headers={"Range": "bytes=0-9"})
    assert response.status == 206
    assert response.headers["Content-Length"] == "10"
    assert response.headers["Content-Range"] == "bytes 0-9/1024"
    assert response.body == b""


def test_viewer_files_support_range_too(host, tmp_library_with_g0001):
    """Range 覆盖观看层静态文件(视频/音频也可能放在观看层引用链上)。"""
    response = raw(host, "GET", "/app/home.js", headers={"Range": "bytes=0-9"})
    assert response.status == 206
    assert len(response.body) == 10


def test_generations_immutable_cache_others_not(host, tmp_library_with_g0001):
    """``generations/**`` 长缓存 immutable;derived/manifest 观看层维持原策略。"""
    _write_blob(host, tmp_library_with_g0001)
    derived = tmp_library_with_g0001 / "derived" / "tskx" / "book.json"
    derived.parent.mkdir(parents=True, exist_ok=True)
    derived.write_text('{"schema":1}', encoding="utf-8")
    immutable = get(host, "/lib/generations/tskx/g0001/blob.bin").headers["Cache-Control"]
    assert "max-age=31536000" in immutable and "immutable" in immutable
    assert get(host, "/lib/manifest.json").headers["Cache-Control"] == "no-store"
    assert get(host, "/lib/derived/tskx/book.json").headers["Cache-Control"] == "no-store"
    assert get(host, "/app/home.js").headers["Cache-Control"] == "no-cache"


def test_large_json_gzipped_when_accepted(host, tmp_library_with_g0001):
    """≥1KB 的 JSON 在客户端接受时 gzip:解压后与原文字节一致,并带 Vary。"""
    payload = '{"pad":"' + "x" * 4096 + '"}'
    (tmp_library_with_g0001 / "derived" / "tskx").mkdir(parents=True, exist_ok=True)
    (tmp_library_with_g0001 / "derived" / "tskx" / "book.json").write_text(payload, encoding="utf-8")
    url = "/lib/derived/tskx/book.json"
    plain = get(host, url)
    assert plain.headers.get("Content-Encoding", "") == ""
    squeezed = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert squeezed.headers["Content-Encoding"] == "gzip"
    assert squeezed.headers["Vary"] == "Accept-Encoding"
    assert gzip.decompress(squeezed.body).decode("utf-8") == payload


def test_large_json_gzip_cache_follows_file_changes(host, tmp_library_with_g0001, monkeypatch):
    """大 JSON 的 gzip 结果按「路径 + mtime + 大小」缓存:同文件复用,改过就重压。"""
    from host.server import _common, _static

    monkeypatch.setattr(_static, "GZIP_CACHE_MIN_BYTES", 1024)
    monkeypatch.setattr(_common, "GZIP_CACHE_MIN_BYTES", 1024)
    monkeypatch.setattr(_common, "_gzip_cache", {})

    path = tmp_library_with_g0001 / "derived" / "tskx" / "book.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    url = "/lib/derived/tskx/book.json"
    path.write_text('{"pad":"' + "a" * 4096 + '"}', encoding="utf-8")
    first = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert gzip.decompress(first.body).startswith(b'{"pad":"aaa')

    # 同一份文件再请求一次:命中缓存,字节完全一致。
    again = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert again.body == first.body
    assert len(_common._gzip_cache) == 1

    # 改写同一路径后必须重新压缩,不能把旧内容当成新内容发出去。
    path.write_text('{"pad":"' + "b" * 8192 + '"}', encoding="utf-8")
    changed = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert gzip.decompress(changed.body).startswith(b'{"pad":"bbb')
    assert len(_common._gzip_cache) == 2


def test_large_json_cache_hit_skips_reading_the_file(host, tmp_library_with_g0001, monkeypatch):
    """命中压缩缓存后不再读原文件:慢盘上每次加载不必再整档扫一遍。"""
    from host.server import _common, _static

    monkeypatch.setattr(_static, "GZIP_CACHE_MIN_BYTES", 1024)
    monkeypatch.setattr(_common, "GZIP_CACHE_MIN_BYTES", 1024)
    monkeypatch.setattr(_common, "_gzip_cache", {})
    path = tmp_library_with_g0001 / "derived" / "tskx" / "book.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"pad":"' + "c" * 4096 + '"}', encoding="utf-8")
    url = "/lib/derived/tskx/book.json"
    first = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert first.headers["Content-Encoding"] == "gzip"

    reads: list[str] = []
    real_read = Path.read_bytes

    def counting_read(self):
        reads.append(self.name)
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read)
    second = raw(host, "GET", url, headers={"Accept-Encoding": "gzip"})
    assert second.body == first.body
    assert reads == []


def test_small_or_unaccepted_or_nonjson_stay_plain(host, tmp_library_with_g0001):
    """小 JSON、未接受 gzip 的客户端、非 JSON 文件都不压缩。"""
    (tmp_library_with_g0001 / "derived" / "tskx").mkdir(parents=True, exist_ok=True)
    (tmp_library_with_g0001 / "derived" / "tskx" / "book.json").write_text('{"a":1}', encoding="utf-8")
    _write_blob(host, tmp_library_with_g0001)
    small = raw(host, "GET", "/lib/derived/tskx/book.json", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in small.headers
    declined = raw(host, "GET", "/lib/manifest.json")
    assert "Content-Encoding" not in declined.headers
    binary = raw(host, "GET", "/lib/generations/tskx/g0001/blob.bin", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in binary.headers


def test_viewer_scripts_gzipped_when_accepted(host, tmp_library_with_g0001):
    """观看层 JS/CSS 也按客户端接受度 gzip:首屏约 1 MB 的模块不再原样传。"""
    plain = get(host, "/app/home.js")
    assert plain.status == 200
    assert "Content-Encoding" not in plain.headers
    squeezed = raw(host, "GET", "/app/home.js", headers={"Accept-Encoding": "gzip"})
    assert squeezed.headers["Content-Encoding"] == "gzip"
    assert squeezed.headers["Vary"] == "Accept-Encoding"
    assert gzip.decompress(squeezed.body) == plain.body


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("/app/home.js", "text/javascript"),
        ("/app/app.css", "text/css"),
        ("/", "text/html"),
    ],
)
def test_viewer_text_assets_revalidate_by_content_etag(host, tmp_library_with_g0001, path, content_type):
    """HTML/JS/CSS 用内容 ETag 验证:不再下发 Last-Modified,命中才回 304。"""
    first = get(host, path)
    assert first.status == 200
    assert first.headers["Content-Type"].startswith(content_type)
    assert first.headers["Cache-Control"] == "no-cache"
    assert "Last-Modified" not in first.headers
    etag = first.headers["ETag"]
    assert etag.startswith('"') and etag.endswith('"')

    again = raw(host, "GET", path, headers={"If-None-Match": etag})
    assert again.status == 304
    assert again.body == b""
    assert again.headers["Cache-Control"] == "no-cache"
    assert again.headers["ETag"] == etag

    # 旧缓存只带时间验证器时不能再被采信:内容可能已经变了。
    stale = raw(
        host, "GET", path,
        headers={"If-Modified-Since": "Wed, 21 Oct 2037 07:28:00 GMT"},
    )
    assert stale.status == 200
    assert stale.body == first.body


def test_viewer_media_still_revalidates_with_last_modified(host, tmp_library_with_g0001):
    """图片等媒体继续按 mtime 缓存:带 Last-Modified,日期未变时回 304。"""
    first = get(host, "/app/assets/brand/liovault-256.png")
    assert first.status == 200
    last_modified = first.headers["Last-Modified"]
    assert last_modified
    assert "ETag" not in first.headers
    again = raw(
        host, "GET", "/app/assets/brand/liovault-256.png",
        headers={"If-Modified-Since": last_modified},
    )
    assert again.status == 304
    assert again.body == b""


def test_viewer_text_asset_ignores_old_mtime_after_upgrade(tmp_path):
    """升级后内容变了但 mtime 未变:旧 ETag 与旧时间验证器都不得命中。"""
    viewer = tmp_path / "viewer"
    (viewer / "app").mkdir(parents=True)
    library = tmp_path / "library"
    library.mkdir()
    games = tmp_path / "games"
    games.mkdir()
    asset = viewer / "app" / "home.js"
    asset.write_bytes(b"export const build = 1\n")
    server = LibraryHost(library, viewer, games_root=games)
    server.start()
    try:
        first = get(server, "/app/home.js")
        etag = first.headers["ETag"]
        cached_mtime = asset.stat().st_mtime

        # 模拟升级:内容换成新版,但安装保留了旧的修改时间。
        asset.write_bytes(b"export const build = 2\n")
        os.utime(asset, (cached_mtime, cached_mtime))

        by_etag = raw(server, "GET", "/app/home.js", headers={"If-None-Match": etag})
        assert by_etag.status == 200
        assert by_etag.body == b"export const build = 2\n"
        by_date = raw(
            server, "GET", "/app/home.js",
            headers={"If-Modified-Since": "Wed, 21 Oct 2037 07:28:00 GMT"},
        )
        assert by_date.status == 200
        assert by_date.body == b"export const build = 2\n"
    finally:
        server.stop()


def test_if_none_match_does_not_replace_range(host, tmp_library_with_g0001):
    """带 Range 的请求仍走 206 切片,不能被条件请求改成 304。"""
    first = get(host, "/app/home.js")
    response = raw(
        host, "GET", "/app/home.js",
        headers={"If-None-Match": first.headers["ETag"], "Range": "bytes=0-9"},
    )
    assert response.status == 206
    assert len(response.body) == 10


def test_no_store_library_data_has_no_validator(host, tmp_library_with_g0001):
    """``no-store`` 的库数据不加 Last-Modified,条件请求也不会回 304。"""
    path = tmp_library_with_g0001 / "derived" / "tskx" / "book.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"schema":1}', encoding="utf-8")
    url = "/lib/derived/tskx/book.json"
    first = get(host, url)
    assert "Last-Modified" not in first.headers
    again = raw(host, "GET", url, headers={"If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT"})
    assert again.status == 200
    assert again.body == first.body


def test_range_slice_is_never_gzipped(host, tmp_library_with_g0001):
    """206 的正文是表示的切片,不再压一层 gzip。"""
    _write_blob(host, tmp_library_with_g0001)
    generation = tmp_library_with_g0001 / "generations" / "tskx" / "g0001"
    big = '{"pad":"' + "x" * 4096 + '"}'
    (generation / "big.json").write_text(big, encoding="utf-8")
    response = raw(
        host, "GET", "/lib/generations/tskx/g0001/big.json",
        headers={"Range": "bytes=0-99", "Accept-Encoding": "gzip"},
    )
    assert response.status == 206
    assert "Content-Encoding" not in response.headers
    assert len(response.body) == 100


def test_config_doc_exposes_library_id(host, tmp_library_with_g0001):
    """``/config.json`` 带库身份;标记缺失时省略该字段,不报错。"""
    from core.library.library_json import ensure_library
    assert "libraryId" not in json.loads(get(host, "/config.json").body)
    mark = ensure_library(tmp_library_with_g0001)
    doc = json.loads(get(host, "/config.json").body)
    assert doc["libraryId"] == mark.library_id


def test_stats_doc_counts_active_generation(host, tmp_library_with_g0001):
    """``/stats.json``:激活代际的 kind 计数/文件数/字节数;字段齐全。"""
    (tmp_library_with_g0001 / "library.json")
    response = get(host, "/stats.json")
    assert response.status == 200
    doc = json.loads(response.body)
    assert doc["schema"] == 1
    game = next(item for item in doc["games"] if item["id"] == "tskx")
    assert game["available"] is True
    assert game["generation"] == "g0001"
    assert game["kinds"]["bg"] == 1
    assert game["files"] == 1
    assert game["bytes"] > 0
    assert game["updatedAt"]


def test_stats_absent_library_is_unavailable(host_empty):
    """空库:游戏仍在列表但 ``available=false``、零值统计(不是 500)。"""
    doc = json.loads(get(host_empty, "/stats.json").body)
    game = doc["games"][0]
    assert game["available"] is False
    assert game["kinds"] == {} and game["bytes"] == 0


def test_stats_bytes_are_unique_across_hardlinked_generations(tmp_path, monkeypatch):
    """多代际互相硬链接时,占用按 inode 去重(不是每代求和)。"""
    import os as os_module

    from host import stats as stats_module

    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(stats_module, "_disk_cache", None)
    monkeypatch.setattr(stats_module, "_unique_cache", {})

    base = tmp_path / "generations" / "tskx"
    for gen in ("g0001", "g0002"):
        (base / gen).mkdir(parents=True)
    shared = base / "g0001" / "a.bin"
    shared.write_bytes(b"x" * 100)
    os_module.link(shared, base / "g0002" / "a.bin")
    (base / "g0002" / "b.bin").write_bytes(b"y" * 30)
    # 朴素求和 = 100 + 100 + 30 = 230;去重 = 100 + 30 = 130。
    assert stats_module.unique_tree_bytes(base) == 130
    assert stats_module.unique_tree_bytes(tmp_path / "missing") == 0


def test_unique_bytes_cache_is_kept_per_directory(tmp_path, monkeypatch):
    """扫描缓存按目录分条:第二个游戏不得挤掉第一个,重启后还能命中磁盘缓存。"""
    from host import stats as stats_module

    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(stats_module, "_unique_cache", {})
    monkeypatch.setattr(stats_module, "_disk_cache", None)

    scans: list[str] = []
    real_scan = stats_module._scan_unique_bytes

    def counting_scan(directory):
        scans.append(Path(directory).name)
        return real_scan(directory)

    monkeypatch.setattr(stats_module, "_scan_unique_bytes", counting_scan)

    first = tmp_path / "generations" / "tskx"
    second = tmp_path / "generations" / "dotabyss"
    for directory, size in ((first, 10), (second, 20)):
        directory.mkdir(parents=True)
        (directory / "x.bin").write_bytes(b"x" * size)

    assert stats_module.unique_tree_bytes(first) == 10
    assert stats_module.unique_tree_bytes(second) == 20
    # 三个游戏轮流统计时,前一个目录仍要命中内存缓存。
    assert stats_module.unique_tree_bytes(first) == 10
    assert scans == ["tskx", "dotabyss"]

    # 清掉内存缓存模拟重启:磁盘缓存仍应命中,不重新扫盘。
    monkeypatch.setattr(stats_module, "_unique_cache", {})
    assert stats_module.unique_tree_bytes(first) == 10
    assert scans == ["tskx", "dotabyss"]


def _bare_handler() -> _RequestHandler:
    """构造一个不绑定套接字的处理器,只测异常分类,不碰真实连接。"""
    handler = object.__new__(_RequestHandler)
    handler.close_connection = False
    return handler


def test_client_disconnect_does_not_trigger_500():
    """浏览器刷新或关闭标签导致的写失败不是内部错误,不能再写 500。"""
    handler = _bare_handler()
    failed: list[tuple] = []

    def broken(method):
        raise ConnectionAbortedError(10053, "aborted")

    handler._serve = broken
    handler._fail = lambda *args, **kwargs: failed.append(args)

    handler._respond("GET")

    assert failed == []
    assert handler.close_connection is True


def test_client_disconnect_while_reading_request_is_normal_close(monkeypatch):
    """读请求行时对端重置连接,按正常关闭处理,不交给 socketserver 打栈。"""
    handler = _bare_handler()

    def broken(self):
        raise ConnectionResetError(10054, "reset")

    monkeypatch.setattr(BaseHTTPRequestHandler, "handle_one_request", broken)

    handler.handle_one_request()

    assert handler.close_connection is True


def test_client_disconnect_while_sending_error_is_swallowed():
    """内部错误转 500 时对端已断开,不能再让第二次写异常逃出去。"""
    handler = _bare_handler()

    def broken(method):
        raise RuntimeError("boom")

    def fail(*args, **kwargs):
        raise ConnectionAbortedError(10053, "aborted")

    handler._serve = broken
    handler._fail = fail

    handler._respond("GET")

    assert handler.close_connection is True


def test_client_disconnect_while_finishing_is_swallowed(monkeypatch):
    """收尾 flush 遇到对端断开时静默结束,不产生请求线程报错。"""
    handler = _bare_handler()

    def broken(self):
        raise BrokenPipeError(32, "broken pipe")

    monkeypatch.setattr(BaseHTTPRequestHandler, "finish", broken)

    handler.finish()


def test_unexpected_error_still_reports_500():
    """断开处理不能吞掉真正的内部错误:非 ``ConnectionError`` 仍要写 500。"""
    handler = _bare_handler()
    calls: list[tuple] = []

    def broken(method):
        raise RuntimeError("boom")

    handler._serve = broken
    handler._fail = lambda status, message, **kwargs: calls.append((status, message))

    handler._respond("GET")

    assert calls and calls[0][0] == 500
    assert "RuntimeError" in calls[0][1]
