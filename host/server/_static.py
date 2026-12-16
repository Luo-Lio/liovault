"""静态文件、库内资源与合成文档路由。"""

from __future__ import annotations

from email.utils import formatdate

from host.home import build_home
from host.registry import build_registry
from host.routes import (
    LOGIN_PAGE_PATH,
    LOGIN_PATHS,
    _csp_for,
    _library_route,
    _Route,
    _static_route,
    game_page_target,
)
from host.server._common import (
    GZIP_CACHE_MIN_BYTES,
    LIBRARY_URL_PREFIX,
    NO_CACHE_HEADERS,
    NO_STORE_HEADERS,
    RANGE_SLICE,
    RANGE_UNSATISFIABLE,
    SECRET_HEADERS,
    _compress_if_accepted,
    _config_doc,
    _content_etag,
    _etag_matches,
    _gzip_lookup,
    _gzip_wanted,
    _json_bytes,
    _not_modified,
    _parse_range,
)
from host.stats import build_stats

#: 用内容 ETag 验证的观看层文本资源：升级后修改时间可能不变。
_CONTENT_VALIDATED_TYPES = frozenset({"text/html", "text/javascript", "text/css"})


class _StaticRoutesMixin:
    """静态文件、Range、压缩与合成文档。"""

    def _send_file(self, route: _Route, method: str) -> None:
        """发送一条文件路由:单段 ``Range`` → 206 切片,越界 → 416,否则整档。

        切片只读请求区间(``seek`` + ``read``),不再为拖动进度整档进内存;
        416 带 ``Content-Range: bytes */size`` 让客户端能重新对齐。

        Args:
            route: 已命中的文件路由。
            method: ``GET`` 或 ``HEAD``。

        Returns:
            None

        复杂度:
            时间 O(响应大小)(切片时为切片长度),空间同阶。
        """
        if route.cache is not None:
            headers = dict(route.cache)
        else:
            headers = dict(NO_STORE_HEADERS if route.kind == "data" else NO_CACHE_HEADERS)
        file_path = route.file
        if file_path is None:
            self._fail(404, "文件资源缺少路径")
            return
        stat = file_path.stat()
        size = stat.st_size
        # 观看层 HTML/JS/CSS 的内容随程序升级变化,但安装或解压可能保留旧的
        # 修改时间。按 mtime 做 If-Modified-Since 比对会把新文件误判成未变化,
        # 浏览器一直用旧界面。文本资源改用内容 ETag 并忽略时间验证器;图片、
        # 音频、视频仍按 mtime 缓存,不牺牲媒体播放性能。
        mime = route.mime.split(";")[0].strip().lower()
        text_asset = (
            route.kind == "viewer" and mime in _CONTENT_VALIDATED_TYPES
        )
        body_bytes: bytes | None = None
        if text_asset:
            body_bytes = file_path.read_bytes()
            etag = _content_etag(body_bytes)
            headers["ETag"] = etag
            if self.headers.get("Range") is None and _etag_matches(
                self.headers.get("If-None-Match"), etag
            ):
                self._send_not_modified(headers)
                return
        elif "no-store" not in headers.get("Cache-Control", ""):
            # 可复用资源带 Last-Modified:``no-cache`` 的观看层媒体每次都校验,
            # 命中就回 304,不必重新传图片。``no-store`` 的库数据不加验证器。
            headers["Last-Modified"] = formatdate(stat.st_mtime, usegmt=True)
            if self.headers.get("Range") is None and _not_modified(
                self.headers.get("If-Modified-Since"), stat.st_mtime
            ):
                self._send_not_modified(headers)
                return
        verdict, start, stop = _parse_range(self.headers.get("Range"), size)
        if verdict == RANGE_UNSATISFIABLE:
            headers["Content-Range"] = f"bytes */{size}"
            self._fail(416, "请求的范围越界", extra_headers=headers)
            return
        if verdict == RANGE_SLICE:
            if body_bytes is not None:
                body = body_bytes[start:stop]
            else:
                with open(file_path, "rb") as handle:
                    handle.seek(start)
                    body = handle.read(stop - start)
            headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
            self._send(
                206,
                route.mime,
                body,
                csp=_csp_for(route.kind),
                extra_headers=headers,
                head_only=method == "HEAD",
            )
            return
        # 大件命中压缩缓存时直接发缓存:慢盘上省掉一次上百 MB 的整档读取。
        cache_key = (str(file_path), stat.st_mtime_ns, size)
        cached = None
        if (
            body_bytes is None
            and size >= GZIP_CACHE_MIN_BYTES
            and _gzip_wanted(route.mime, self.headers.get("Accept-Encoding"))
        ):
            cached = _gzip_lookup(cache_key)
        if cached is not None:
            body, extra = cached, {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
        else:
            body = body_bytes if body_bytes is not None else file_path.read_bytes()
            # 整档才考虑 gzip;206 的正文是表示的切片,压了 Content-Range 就对不上了。
            # 文本资源已按内容验证,不能再用 mtime+大小当压缩缓存键:同一时间戳
            # 下的新内容会命中旧压缩结果,因此直接重压。
            body, extra = _compress_if_accepted(
                body,
                route.mime,
                self.headers.get("Accept-Encoding"),
                cache_key=None if body_bytes is not None else cache_key,
            )
        headers.update(extra)
        self._send(
            200,
            route.mime,
            body,
            csp=_csp_for(route.kind),
            extra_headers=headers,
            head_only=method == "HEAD",
        )

    def _viewer_route_for_game(self, game_id: str, rel: str) -> _Route | None:
        """解析游戏专属静态文件：插件观看层优先，否则回退主观看层。

        游戏页与品牌素材都走这里。``/app/games/<id>/**`` 与
        ``/app/assets/games/<id>/**`` 只按路径里的游戏 id 查对应插件，
        不会让一个插件覆盖其他插件或主程序的共享资源。

        Args:
            game_id: 游戏 id。
            rel: 相对观看层根的路径（如 ``app/games/dotabyss/page.css``）。

        Returns:
            _Route | None: 命中时为路由。

        复杂度:
            时间 O(路径段数 + realpath + stat)，空间 O(1)。
        """
        plugins = getattr(self.host, "plugins", None)
        if plugins is not None:
            viewer = plugins.viewer_for(game_id)
            if viewer is not None:
                route = _static_route(viewer, rel, "viewer")
                if route is not None:
                    return route
        return _static_route(self.host.viewer_root, rel, "viewer")

    def _route(self) -> _Route | None:
        """把请求路径解析成一条已登记路由;未知/越界/目录一律 ``None``。

        Returns:
            _Route | None: 命中时为路由;否则 ``None``(调用方转 404)。

        复杂度:
            时间 O(路径段数 + realpath),空间 O(1)。
        """
        path = self._decoded_path()
        if path is None:
            return None
        if path == "/":
            # 观看层入口固定映射到 viewer/index.html(不做 302,也不列目录)。
            return _static_route(self.host.viewer_root, "index.html", "viewer")
        if path in LOGIN_PATHS:
            # 登录页:未认证的局域网客户端唯一能打开的页面。
            return _static_route(self.host.viewer_root, LOGIN_PAGE_PATH[1:], "viewer")
        if path in ("/panel", "/panel/"):
            # 控制面板:服务地址、设置、日志与任务都在这一页。
            return _static_route(self.host.viewer_root, "app/pages/panel/index.html", "viewer")
        target = game_page_target(path, self.host.allowed_games)
        if target is not None:
            game_id = target.split("/")[3]
            return self._viewer_route_for_game(game_id, target[1:])
        game_page_prefix = "/app/games/"
        game_page_suffix = "/index.html"
        if path.startswith(game_page_prefix) and path.endswith(game_page_suffix):
            game_id = path[len(game_page_prefix):-len(game_page_suffix)]
            if game_id not in self.host.allowed_games or "/" in game_id:
                return None
            return self._viewer_route_for_game(game_id, path[1:])
        if path.startswith("/app/games/"):
            parts = path.split("/")
            if len(parts) >= 5 and parts[3] in self.host.allowed_games:
                return self._viewer_route_for_game(parts[3], path[1:])
        if path.startswith("/app/assets/games/"):
            parts = path.split("/")
            if len(parts) >= 6 and parts[4] in self.host.allowed_games:
                return self._viewer_route_for_game(parts[4], path[1:])
        if path.startswith("/app/"):
            return _static_route(self.host.viewer_root, path[1:], "viewer")
        if path.startswith("/vendor/") and self.host.vendor_root is not None:
            return _static_route(self.host.vendor_root, path[len("/vendor/"):], "viewer")
        if path == "/config.json":
            return _Route("data", None, "config", "application/json; charset=utf-8")
        if path == "/registry.json":
            return _Route("data", None, "registry", "application/json; charset=utf-8")
        if path == "/home.json":
            return _Route("data", None, "home", "application/json; charset=utf-8")
        if path == "/stats.json":
            return _Route("data", None, "stats", "application/json; charset=utf-8")
        if path.startswith(LIBRARY_URL_PREFIX + "/"):
            return _library_route(self.host.library_root, path[len(LIBRARY_URL_PREFIX) + 1 :])
        return None

    def _content(self, route: _Route) -> tuple[str, bytes, dict[str, str]]:
        """取出一条**合成文档**路由的响应内容(每次请求重建)。

        Args:
            route: 已命中的路由(必须是合成文档)。

        Returns:
            tuple: ``(Content-Type, 正文字节, 附加响应头)``。

        Raises:
            OSError: 文档构建读取库数据失败(由调用方转 500)。
            RuntimeError: 路由既不是静态文件也不是已知合成文档(不应发生)。

        复杂度:
            时间 O(文档大小),空间同阶。
        """
        if route.doc == "config":
            # 携带库身份 → 不可缓存、无 CORS;标记损坏显式 500。
            return route.mime, _json_bytes(_config_doc(self.host.library_root)), dict(SECRET_HEADERS)
        if route.doc == "registry":
            # 每次请求重建:采集出新代际后观看层的「重新读取」必须能看到它。
            doc = build_registry(
                self.host.games_root,
                self.host.library_root,
                plugins=self.host.plugins,
            )
            return route.mime, _json_bytes(doc), dict(NO_STORE_HEADERS)
        if route.doc == "home":
            # 同 registry:用户改完 home.json 刷新即可见,不需要重启服务。
            return route.mime, _json_bytes(build_home(self.host.library_root)), dict(NO_STORE_HEADERS)
        if route.doc == "stats":
            # 主页游戏卡片统计:激活代际的 index 统计(mtime 记忆化)。
            registry = build_registry(
                self.host.games_root,
                self.host.library_root,
                plugins=self.host.plugins,
            )
            return route.mime, _json_bytes(build_stats(self.host.library_root, registry.get("games", []))), dict(NO_STORE_HEADERS)
        raise RuntimeError(f"路由既无文件也无合成文档: {route!r}")
