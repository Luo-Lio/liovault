"""``LibraryHost`` 与带并发上限的 HTTP 服务实现。"""

from __future__ import annotations

import contextlib
import dataclasses
import ipaddress
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from collector.wizard import discover_game_ids
from core.library.schema import IncompatibleLibrary
from core.library.seed import SeedError, publish_seed
from core.paths import default_catalog_cache_root, default_index_path
from host.auth import AuthStore
from host.plugin_jobs import PluginInstallJobs
from host.server._common import MAX_CONNECTIONS
from host.server.handler import _RequestHandler


class _LimitedThreadingHTTPServer(ThreadingHTTPServer):
    """带并发上限的线程 HTTP 服务:超限的连接立即 503 关闭。

    达到上限时 ``get_request`` 仍接受连接,但处理前检查活跃数:超限直接回
    503 并关闭 —— 不排队堆积线程(局域网观看端是少量长连接,突发即异常)。
    """

    #: 处理标志:拒绝时不再走常规 handle。
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address, handler):
        """登记并启动;活跃连接计数从 0 开始。"""
        self._active = 0
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        """并发超限时回 503 并关闭,否则按常规处理并计数。"""
        if self._active >= MAX_CONNECTIONS:
            self._reject_busy(request)
            return
        self._active += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._active -= 1
            raise

    def process_request_thread(self, request, client_address):
        """线程主体结束后归还计数。"""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._active -= 1

    def _reject_busy(self, request) -> None:
        """给超限连接回一条最小 503 并关闭。"""
        try:
            request.sendall(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Type: text/plain; charset=utf-8\r\n"
                b"Content-Length: 15\r\n"
                b"Connection: close\r\n"
                b"\r\n"
                b"503 busy, retry"
            )
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                request.shutdown(2)
            with contextlib.suppress(OSError):
                request.close()


def build_handler(host: LibraryHost) -> type[BaseHTTPRequestHandler]:
    """返回**绑定到该 host 实例**的请求处理器类。

    ``socketserver`` 只用 ``(request, client_address, server)`` 三个位置参数实例化
    处理器,因此这里用子类把 host 绑成类属性,而不是给构造函数加参数。

    Args:
        host: 要绑定的 :class:`LibraryHost`。

    Returns:
        type[BaseHTTPRequestHandler]: 可直接交给 :class:`ThreadingHTTPServer` 的处理器类。

    复杂度:
        时间/空间 O(1)(只建一个类对象)。
    """
    bound_host = host

    class _BoundHandler(_RequestHandler):
        """绑定到单个 :class:`LibraryHost` 的处理器。"""

        host = bound_host

    return _BoundHandler


class LibraryHost:
    """只读观看服务 + 任务队列(HTTP,绑 ``127.0.0.1``)。

    Attributes:
        library_root: 库根目录(只读;采集写入由任务子系统在后台线程进行)。
        viewer_root: 观看层静态文件根(``viewer/``)。
        workspace_root: 源码工作区根,由 ``<workspace>/LioVault/viewer`` 布局推导。
        games_root: 游戏注册目录(``games/``,读 ``<id>/game.json``)。
        vendor_root: 可选的本机第三方运行时根(``/vendor`` 静态路由)。
        tasks: 任务管理器(``None`` 表示未装配,``/api/**`` 一律 404)。
        auth: 跨端访问凭证(``None`` 表示未装配,局域网请求除登录/状态外 401)。
        allowed_games: 已注册游戏 id 集合(任务 API 的 payload 校验用)。
        verify_fn: 可选的代际校验回调(``game -> VerifyReport``;未配置时
            ``/api/verify`` 报 503)。
        uninstall_fn: 可选的卸载回调(``game -> dict``;未配置时
            ``/api/games/<id>/uninstall`` 报 503)。
        port: 监听端口;``start()`` 之前为请求值(缺省 0)。
    """

    def __init__(
        self,
        library_root: str | os.PathLike[str],
        viewer_root: str | os.PathLike[str],
        *,
        games_root: str | os.PathLike[str],
        vendor_root: str | os.PathLike[str] | None = None,
        tasks=None,
        allowed_games: frozenset[str] | set[str] = frozenset(),
        verify_fn=None,
        settings_reader=None,
        settings_applier=None,
        uninstall_fn=None,
        apps_reader=None,
        install_fn=None,
        app_update=None,
        game_update=None,
        diagnostics_fn=None,
        activate_fn=None,
        pick_path_fn=None,
        auth: AuthStore | None = None,
        version: str = "0.0.1",
        task_history: list | None = None,
        log_reader=None,
        library_location=None,
        library_cleanup=None,
        repair=None,
        plugins=None,
        plugin_repository=None,
        download_index_path: Callable[[str], Path] | None = None,
        catalog_cache_path: Callable[[str], Path] | None = None,
        port: int = 0,
        lan_enabled: bool = False,
        lan_address: str = "0.0.0.0",
    ) -> None:
        """登记服务参数(不绑定端口;端口在 :meth:`start` 时才占用)。

        Args:
            library_root: 库根目录(不存在也允许:空库是正常状态)。
            viewer_root: 观看层静态文件根。
            games_root: 游戏注册目录。
            vendor_root: 本机第三方运行时根目录;``None`` 表示不提供 ``/vendor``。
            tasks: 任务管理器(如 :class:`~collector.tasks.TaskManager`;
                ``None`` = 不装配任务 API)。
            allowed_games: 已注册游戏 id 集合。
            verify_fn: 可选校验回调。
            settings_reader: 读设置的回调(``() -> Settings``;``None`` = 不装配)。
            settings_applier: 应用新设置的回调(``(Settings) -> Settings``,
                负责落盘与应用;``None`` = 不装配)。
            uninstall_fn: 卸载回调(``(game) -> dict``;``None`` = 不开放卸载)。
            apps_reader: 应用列表回调(``() -> dict``;``None`` = 不装配
                ``/api/apps``)。
            install_fn: 安装回调(``(game) -> task_id``,内部做空间预检;
                ``None`` = 不开放安装)。
            app_update: 程序更新服务(``AppUpdateService``);``None`` = 不装配
                ``/api/update/app``。
            game_update: 游戏更新服务(``GameUpdateCenter``);``None`` = 不装配
                ``/api/update/games``。
            diagnostics_fn: 诊断导出回调(``() -> bytes``;``None`` = 不开放导出)。
            activate_fn: 单实例唤起回调(``() -> None``;``None`` = 不开放唤起)。
            pick_path_fn: 本机原生路径选择回调(``kind -> path``;``None`` = 不开放选择)。
            auth: 跨端访问凭证(``AuthStore``);``None`` = 未装配,局域网请求
                除登录/状态外一律 401。
            version: 读取库版本失败时使用的应用版本，缺省 ``0.0.1``。
            task_history: 任务日志读回的历史(``to_wire`` 形状;``/api/tasks``
            把它与活任务合并)。
            log_reader: 读取最近服务日志的回调(``limit -> list[str]``;
                ``None`` 时 ``/api/logs/tail`` 返回空列表)。
            library_location: 存储位置服务(:class:`~host.library_location.
                LibraryLocationService`);``None`` = 不开放 ``/api/library/*``。
            library_cleanup: 残留资源清理服务(:class:`~host.library_cleanup.
                LibraryCleanupService`);``None`` = 不装配 ``/api/library/cleanup/*``。
            repair: 安全修复服务(:class:`~host.repair.RepairService`);
                ``None`` = 未装配 ``/api/repair/*``。
            plugins: 可选的插件管理器;用于注册表、应用列表与插件页面路由。
            download_index_path: 某游戏的官方下载清单缓存路径;省略时用
                :func:`core.paths.default_index_path`。插件快照发布时用它补齐
                首次按需下载所需的清单。
            catalog_cache_path: 某游戏的 catalog 缓存根;省略时用
                :func:`core.paths.default_catalog_cache_root`。快照携带的
                catalog 解压到其下 ``catalog/``，供按需下载绑定目录。
            port: 监听端口;``0`` 表示由系统分配(测试与 launcher 用 0)。
            lan_enabled: 局域网开关;开 = 绑 ``lan_address``,关 = 只绑回环。
            lan_address: 局域网绑定地址;``0.0.0.0`` = 全部网卡。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self.library_root = Path(library_root)
        self.viewer_root = Path(viewer_root)
        self.workspace_root = self.viewer_root.parent.parent
        self.games_root = Path(games_root)
        self.vendor_root = Path(vendor_root) if vendor_root is not None else None
        self.advertiser: Any = None
        self.tasks = tasks
        self.allowed_games = frozenset(allowed_games)
        self.verify_fn = verify_fn
        self.uninstall_fn = uninstall_fn
        self.apps_reader = apps_reader
        self.install_fn = install_fn
        self.app_update = app_update
        self.game_update = game_update
        self.diagnostics_fn = diagnostics_fn
        self.activate_fn = activate_fn
        self.pick_path_fn = pick_path_fn
        self.auth = auth
        self.version = str(version)
        self.settings_reader = settings_reader
        self.settings_applier = settings_applier
        self.task_history = list(task_history) if task_history else []
        self.log_reader = log_reader
        self.library_location = library_location
        self.library_cleanup = library_cleanup
        self.repair = repair
        self.plugins = plugins
        self.plugin_repository = plugin_repository
        self.plugin_install_jobs = PluginInstallJobs()
        self.download_index_path = (
            download_index_path
            if download_index_path is not None
            else lambda game: default_index_path(game)
        )
        self.catalog_cache_path = (
            catalog_cache_path
            if catalog_cache_path is not None
            else lambda game: default_catalog_cache_root(game)
        )
        # 程序更新安装前由服务进程主动退出;真正的「怎么退」由 CLI 接线注入。
        self.request_shutdown_fn = None
        self.port = int(port)
        self.lan_enabled = bool(lan_enabled)
        self.lan_address = lan_address
        self.started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._started_monotonic = time.monotonic()
        self._client_lock = threading.Lock()
        self._client_seen: dict[str, float] = {}
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def refresh_plugin_games(self) -> None:
        """插件安装或移除后刷新请求侧的游戏白名单与更新缓存。

        插件管理器本身已由 :mod:`host.plugin_admin` 重新扫描；这里补上
        ``allowed_games`` 与游戏更新中心的缓存，让新装插件立刻能打开页面、
        参与开任务，移除的插件也不再出现在接口里。已经打开的游戏页需要刷新
        浏览器页面才会重新取新版本。

        Returns:
            None

        复杂度:
            时间 O(游戏数 + 插件数),空间 O(游戏数)。
        """
        if self.plugins is None:
            return
        self.allowed_games = frozenset(
            discover_game_ids(self.games_root, plugins=self.plugins)
        )
        if self.game_update is not None:
            self.game_update.invalidate()

    def publish_plugin_seed(self, plugin_id: str) -> dict | None:
        """把某个已生效插件自带的目录快照发布到资源库。

        插件安装接口刷新插件管理器后调用；已有真实代际时不覆盖，已有元数据
        快照时只有自带快照代际更新才替换，本地更新的快照保留。发布失败不阻断
        插件安装，结果里带 ``status=error`` 与原因，插件本身仍可正常使用。

        Args:
            plugin_id: 插件 id，同时作为游戏 id。

        Returns:
            dict | None: 快照结果；插件没有 ``seed/seed.json`` 时为 ``None``。

        复杂度:
            时间 O(快照文件总字节数)，空间 O(单文件大小)。
        """
        if self.plugins is None:
            return None
        lookup = getattr(self.plugins, "get", None)
        if not callable(lookup):
            return None
        plugin = lookup(plugin_id)
        if plugin is None:
            return None
        # 打包后的插件把 seed 放在 Python 包目录内（``plugins/<id>/<id>/seed``）；
        # 开发模式与随程序发布的插件直接放在插件根。两处都认，安装包与源码目录
        # 用同一套发布逻辑。
        candidates = [plugin.root / "seed", plugin.root / plugin.id / "seed"]
        seed_root = next(
            (path for path in candidates if (path / "seed.json").is_file()), None
        )
        if seed_root is None:
            return None
        try:
            result = publish_seed(
                self.library_root,
                plugin_id,
                seed_root,
                download_index_path=self.download_index_path(plugin_id),
                catalog_cache_path=self.catalog_cache_path(plugin_id),
            )
        except (SeedError, OSError, ValueError, IncompatibleLibrary) as exc:
            return {"status": "error", "game": plugin_id, "error": str(exc)}
        if result.status == "published" and self.game_update is not None:
            self.game_update.invalidate()
        return dataclasses.asdict(result)

    def publish_missing_seeds(self) -> list[dict]:
        """为所有自带快照的插件补发布一次。

        启动时调用一次，覆盖「插件已在旧版本装好、升级程序后才获得快照能力」
        的情况；已有真实代际的游戏、以及本地快照比自带更新的游戏会被
        :func:`publish_seed` 跳过。

        Returns:
            list[dict]: 每个带快照插件的发布结果（没有快照的不出现）。

        复杂度:
            时间 O(带快照插件数 × 快照文件总字节数)，空间 O(单文件大小)。
        """
        if self.plugins is None:
            return []
        list_plugins = getattr(self.plugins, "plugins", None)
        if not callable(list_plugins):
            return []
        results: list[dict] = []
        for plugin in list_plugins():
            result = self.publish_plugin_seed(plugin.id)
            if result is not None:
                results.append(result)
        return results


    def build_handler(self) -> type[BaseHTTPRequestHandler]:
        """返回绑定到本实例的处理器类(见 :func:`build_handler`)。

        Returns:
            type[BaseHTTPRequestHandler]: 处理器类。

        复杂度:
            时间/空间 O(1)。
        """
        return build_handler(self)

    def start(self) -> int:
        """启动服务(后台线程),返回实际端口。

        绑定地址:局域网关闭 → ``127.0.0.1``;开启 → ``lan_address``
        (缺省 ``0.0.0.0`` = 全部网卡)。``port=0`` 由系统分配。

        Returns:
            int: 实际监听端口(``port=0`` 时为系统分配值)。

        Raises:
            OSError: 绑定失败(端口被占用、网卡地址不存在等)。

        复杂度:
            时间/空间 O(1)。
        """
        try:
            self.publish_missing_seeds()
        except Exception as exc:
            from host.logs import get_logger

            get_logger("host").warning("插件目录快照发布失败: %s", exc)
        bind_host = self.lan_address if self.lan_enabled else "127.0.0.1"
        self._httpd = _LimitedThreadingHTTPServer((bind_host, self.port), self.build_handler())
        # 每个连接一个 daemon 线程:stop() 不必等连接关闭,也不会拖住进程退出。
        self._httpd.daemon_threads = True
        self.port = int(self._httpd.server_address[1])
        # poll_interval 调小于缺省 0.5s:shutdown() 要等循环下一轮才发现标志,
        # 小值让 fixture 的 stop() 立刻返回(否则每个用例白等半秒)。
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, name="dsv-host",
            daemon=True,
        )
        self._thread.start()
        return self.port

    def stop(self) -> None:
        """停止服务并释放端口(幂等;未启动时为无操作)。

        顺序:``shutdown()`` 结束 ``serve_forever`` 循环 → ``server_close()`` 释放套接字
        → join 后台线程。fixture 依赖它保证用例结束后不留孤儿服务。

        Returns:
            None

        复杂度:
            时间 O(一个请求的处理时间),空间 O(1)。
        """
        httpd, self._httpd = self._httpd, None
        if httpd is None:
            return
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def note_client(self, ip: str) -> None:
        """记录非回环客户端最近一次访问时间，按 IP 地址去重。

        Args:
            ip: HTTP 连接的远端地址。

        Returns:
            None. 无效或回环地址不写入客户端表。

        复杂度:
            时间/空间 O(1)。
        """
        try:
            address = ipaddress.ip_address(str(ip).split("%", 1)[0])
        except ValueError:
            return
        mapped = getattr(address, "ipv4_mapped", None)
        if address.is_loopback or (mapped is not None and mapped.is_loopback):
            return
        with self._client_lock:
            self._client_seen[str(address)] = time.monotonic()

    def lan_client_count(self, window: float = 120.0) -> int:
        """返回时间窗口内的非回环客户端数，并剔除过期地址。

        Args:
            window: 有效时间窗口秒数，缺省为 120 秒。

        Returns:
            int: 有效窗口内唯一客户端 IP 数；非法窗口返回 0。

        复杂度:
            时间 O(已记录客户端数),空间 O(保留客户端数)。
        """
        try:
            duration = max(0.0, float(window))
        except (TypeError, ValueError):
            return 0
        cutoff = time.monotonic() - duration
        with self._client_lock:
            self._client_seen = {
                ip: seen_at
                for ip, seen_at in self._client_seen.items()
                if seen_at >= cutoff
            }
            return len(self._client_seen)
