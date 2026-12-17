"""启动只读观看服务与内嵌任务队列(单进程)。

形态:**只有一个进程、一个端口**。采集/校验任务由
:class:`~collector.tasks.TaskManager` 在本进程的后台线程里跑,经同源 ``/api``
暴露(见 ``host.server``);向导子进程、首行握手与 URL 令牌全部退役。

设置在启动时读 :mod:`host.settings`(用户数据目录,缺省端口
10721),监听端口与局域网绑定据此决定;``/api/settings`` 的写入落盘并即时
生效——**端口与局域网绑定变更通过重建监听线程完成**(失败自动回滚旧值)。

:class:`Launcher` 同时持有跨 host 复用的对象(设置、AuthStore、任务日志、
任务历史与 CLI 注入的回调),因此存储位置迁移/接管完成后可以在**同一端口**
重建并启动新的 :class:`~host.server.LibraryHost`,不必重启进程。
"""

from __future__ import annotations

import dataclasses
import os
import threading
import webbrowser
from pathlib import Path

from collector.task_logs import TaskLogStore
from collector.tasks import TaskManager
from collector.wizard import discover_game_ids, make_runner, make_verify_fn
from core.identity import PLUGIN_INDEX_URL, PLUGIN_KEY_ID, plugin_public_key_bytes
from core.library.library_json import LibraryMarkError, read_library
from core.library.schema import IncompatibleLibrary
from core.netproxy import ProxyOpener, system_proxy
from core.paths import default_index_path, writable_root
from core.plugins import PluginManager
from core.version import APP_VERSION
from host import logs
from host.app_update import AppUpdateService
from host.apps import list_apps, start_install
from host.auth import AUTH_NAME, AuthStore
from host.game_update import GameUpdateCenter
from host.library_cleanup import LibraryCleanupService
from host.library_location import LibraryLocationService
from host.logs import get_logger
from host.maintenance import make_uninstall_fn
from host.mdns import Advertiser
from host.path_picker import pick_path
from host.plugin_repository import PluginRepository
from host.repair import RepairService
from host.server import LibraryHost
from host.settings import Settings, load_settings, save_settings, settings_path
from host.task_journal import TaskJournal, load_journal, prune_history
from host.translation_source import TranslationSourceService

#: 采集成功后保留的旧索引个数。界面不再暴露这项设置:固定留上一版,
#: 采集结果不对时维护者可以手动把 manifest 指回去。注意 ``0`` 在本项目的
#: 采集与更新任务里表示关闭自动回收,不是「只留当前版本」;要只留当前版本
#: 需另加语义,不能直接把这里改成 0。
RETAINED_INDEX_VERSIONS = 1

#: 启动时读回的任务历史最多保留条数;超出部分直接压缩掉。
TASK_HISTORY_LIMIT = 120

#: 后台清理过期的终态任务与历史记录的间隔(秒)。
TASK_PRUNE_INTERVAL_SECONDS = 3600.0


class Launcher:
    """只读服务(含任务队列)的生命周期持有者。

    Attributes:
        readonly_port: 实际监听端口。
        url: 观看层主页地址。
        activate_fn: CLI 注入的单实例唤起回调(跨 host 保留)。
        request_shutdown_fn: CLI 注入的退出回调(跨 host 保留)。
        diagnostics_fn: CLI 注入的诊断导出回调(跨 host 保留)。
    """

    def __init__(
        self,
        library_root,
        viewer_root,
        games_root,
        *,
        settings: Settings | None = None,
        vendor_root=None,
        cache_dir=None,
        index_path=None,
        cdn=None,
        opener=None,
        auth: AuthStore | None = None,
        journal: TaskJournal | None = None,
        task_logs: TaskLogStore | None = None,
        dev_plugin_dirs=None,
    ) -> None:
        """装配首个 host(不启动监听)。

        Args:
            library_root: 库根目录。
            viewer_root: 观看层静态资源根。
            games_root: 游戏注册目录。
            settings: 当前设置;``None`` 时读设置文件。
            vendor_root: 本机第三方运行时根目录;``None`` 表示不提供运行时。
            cache_dir: bundle 缓存(``None`` = 默认)。
            index_path: 下载索引(``None`` = 默认)。
            cdn: 可选 CDN 根地址。
            opener: 可注入的 urllib opener(测试离线用)。
            auth: 跨端访问凭证;``None`` 时按设置目录创建。
            journal: 任务落盘日志;``None`` 时用默认路径。
            task_logs: 任务时间线存储;``None`` 时新建。
            dev_plugin_dirs: 未打包的开发插件仓目录，可重复；仅开发用。

        Returns:
            None

        复杂度:
            时间 O(启动读回的任务历史 + 任务日志大小),空间 O(历史条数)。
        """
        self._settings: dict[str, Settings] = {
            "current": settings if settings is not None else load_settings()
        }
        self._viewer_root = Path(viewer_root)
        self._games_root = Path(games_root)
        self._dev_plugin_dirs = tuple(Path(root) for root in dev_plugin_dirs or ())
        self._plugins = PluginManager(
            self._games_root,
            installed_root=writable_root() / "plugins",
            dev_roots=self._dev_plugin_dirs,
            viewer_root=self._viewer_root,
            public_key=plugin_public_key_bytes(),
            plugin_key_id=PLUGIN_KEY_ID,
            app_version=APP_VERSION,
        )
        self._vendor_root = Path(vendor_root) if vendor_root is not None else None
        self._cache_dir = cache_dir
        self._index_path = index_path
        self._cdn = cdn
        self._opener = opener
        # 程序更新、插件更新与翻译源取回共用代理设置;其它外部请求保持原样。
        self._update_opener = opener if opener is not None else ProxyOpener(self._update_proxy)
        self._plugin_repository = PluginRepository(
            PLUGIN_INDEX_URL, opener=self._update_opener
        )
        self._auth = (
            auth if auth is not None else AuthStore(settings_path().with_name(AUTH_NAME))
        )
        self._journal = journal if journal is not None else TaskJournal()
        self._task_logs = task_logs if task_logs is not None else TaskLogStore()
        self._history_lock = threading.RLock()
        self._history = self._load_history(self._settings["current"])
        # 重建 host 与改设置共用一把可重入锁:切换进行中不会有第二个切换插进来。
        self._switch_lock = threading.RLock()
        self._prune_stop = threading.Event()
        self._prune_thread: threading.Thread | None = None
        self._stopped = False
        self._activate_fn = None
        self._request_shutdown_fn = None
        self._diagnostics_fn = None
        self._host: LibraryHost | None = None
        self._location = LibraryLocationService(
            current_root=(
                lambda: Path(self._host.library_root)
                if self._host is not None
                else Path(library_root)
            ),
            switch_root=self.switch_library,
            current_storage_root=lambda: Path(os.path.abspath(str(writable_root()))),
            save_storage_migration=self._save_storage_migration,
            tasks_provider=lambda: (
                self._host.tasks if self._host is not None else None
            ),
        )
        self._cleanup = LibraryCleanupService(
            current_root=(
                lambda: Path(self._host.library_root)
                if self._host is not None
                else Path(library_root)
            ),
            tasks_provider=lambda: (
                self._host.tasks if self._host is not None else None
            ),
            on_library_changed=self._location.invalidate_size_cache,
        )
        self._repair = RepairService(
            get_settings=lambda: self._settings["current"],
            save_settings=self._save_repair_settings,
            plugins_root=lambda: self._plugins.installed_root,
            plugin_refresh=self._refresh_repair_plugins,
            tasks_provider=lambda: (
                self._host.tasks if self._host is not None else None
            ),
            library_root_provider=(
                lambda: Path(self._host.library_root)
                if self._host is not None
                else Path(library_root)
            ),
        )
        self._host = self._build_host(Path(library_root))
        self.readonly_port = self._host.port
        self.url = f"http://127.0.0.1:{self.readonly_port}/"

    # --- 生命周期 -------------------------------------------------------------

    def start(self) -> int:
        """启动首個服务(与 :meth:`stop` 配对)。

        Returns:
            int: 实际监听端口。

        Raises:
            OSError: 端口绑定失败。

        复杂度:
            时间/空间 O(1)。
        """
        host = self._require_host()
        host.start()
        self.readonly_port = host.port
        self.url = f"http://127.0.0.1:{self.readonly_port}/"
        advertiser = getattr(host, "advertiser", None)
        if advertiser is not None:
            advertiser.update(host.port, host.lan_enabled, host.lan_address)
        self._start_pruner()
        get_logger("host").info("服务启动")
        return host.port

    def stop(self) -> None:
        """停止服务(注销 mDNS、释放端口;幂等,可重复调用)。

        Returns:
            None

        复杂度:
            时间 O(一个请求的处理时间),空间 O(1)。
        """
        self._stop_pruner()
        with self._switch_lock:
            if self._stopped:
                return
            self._stopped = True
            host = self._host
        if host is None:
            return
        advertiser = getattr(host, "advertiser", None)
        if advertiser is not None:
            advertiser.stop()
        game_update = getattr(host, "game_update", None)
        if game_update is not None:
            game_update.stop_background_check()
        host.stop()
        get_logger("host").info("服务停止")

    def _start_pruner(self) -> None:
        """启动后台清理线程(幂等;守护线程,不阻塞退出)。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        if self._prune_thread is not None and self._prune_thread.is_alive():
            return
        self._prune_stop.clear()
        self._prune_thread = threading.Thread(
            target=self._prune_loop,
            name="task-pruner",
            daemon=True,
        )
        self._prune_thread.start()

    def _stop_pruner(self) -> None:
        """通知后台清理线程退出并短暂等待,避免测试或退出时悬挂。

        Returns:
            None

        复杂度:
            时间 O(最多约 2 秒),空间 O(1)。
        """
        self._prune_stop.set()
        thread = self._prune_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._prune_thread = None

    def _prune_loop(self) -> None:
        """按固定间隔清理三款游戏的终态任务与过期历史记录。

        Returns:
            None

        复杂度:
            每次唤醒 O(任务数 + 历史条数),空间 O(被清理记录数)。
        """
        while not self._prune_stop.wait(TASK_PRUNE_INTERVAL_SECONDS):
            try:
                with self._switch_lock:
                    host = self._host
                    if host is None or host.tasks is None:
                        continue
                    host.tasks.prune_finished()
                    retention = self._settings["current"].task_retention_days * 24 * 3600.0
                self._prune_history(retention)
            except Exception as exc:
                get_logger("host").warning("定时清理任务记录失败: %s", exc)

    def _prune_history(self, retention_seconds: float) -> None:
        """按保留期清理跨进程历史,必要时重写任务日志。

        Args:
            retention_seconds: 终态记录保留秒数。

        Returns:
            None

        复杂度:
            时间 O(历史条数 + 每游戏排序),空间 O(保留记录数)。
        """
        with self._history_lock:
            retained = prune_history(
                self._history,
                retention_seconds=retention_seconds,
            )
            if len(retained) == len(self._history):
                return
            self._history[:] = retained
            self._journal.rewrite(self._history)

    # --- 跨 host 回调 ---------------------------------------------------------

    @property
    def activate_fn(self):
        """返回当前 CLI 注入的唤起回调。"""
        return self._activate_fn

    @activate_fn.setter
    def activate_fn(self, callback) -> None:
        """设置唤起回调,并立即应用到当前 host。"""
        self._activate_fn = callback
        if self._host is not None:
            self._host.activate_fn = callback

    @property
    def request_shutdown_fn(self):
        """返回当前 CLI 注入的退出回调。"""
        return self._request_shutdown_fn

    @request_shutdown_fn.setter
    def request_shutdown_fn(self, callback) -> None:
        """设置退出回调,并立即应用到当前 host。"""
        self._request_shutdown_fn = callback
        if self._host is not None:
            self._host.request_shutdown_fn = callback

    @property
    def diagnostics_fn(self):
        """返回当前 CLI 注入的诊断导出回调。"""
        return self._diagnostics_fn

    @diagnostics_fn.setter
    def diagnostics_fn(self, callback) -> None:
        """设置诊断导出回调,并立即应用到当前 host。"""
        self._diagnostics_fn = callback
        if self._host is not None:
            self._host.diagnostics_fn = callback

    # --- 存储位置切换 ---------------------------------------------------------

    def _save_storage_migration(
        self, new_storage_root: Path, new_library_root: Path | None
    ) -> None:
        """只持久化新存储根设置,不更改当前进程使用的路径。"""
        with self._switch_lock:
            current = self._settings["current"]
            next_settings = dataclasses.replace(
                current,
                storage_root=str(new_storage_root),
                library_root=(
                    str(new_library_root)
                    if new_library_root is not None
                    else current.library_root
                ),
            )
            save_settings(next_settings)
            self._settings["current"] = next_settings

    def _save_repair_settings(self, next_settings: Settings) -> None:
        """只保存修复后的路径设置，不切换当前进程正在使用的根目录。"""
        with self._switch_lock:
            save_settings(next_settings)
            self._settings["current"] = next_settings

    def _refresh_repair_plugins(self) -> None:
        """刷新安装插件，并同步当前 host 的游戏白名单与更新缓存。"""
        self._plugins.refresh()
        if self._host is not None:
            self._host.refresh_plugin_games()

    def switch_library(self, new_root) -> None:
        """把运行中的服务切到另一个已校验的库目录(同端口,不重启进程)。

        顺序:

        1. 先把旧 host 的活任务快照并入共享历史;
        2. 构建新 host(此时不绑定端口);
        3. 落盘新的 ``libraryRoot``(失败则完全不动旧服务);
        4. 停旧 host、同端口启动新 host;
        5. 新 host 起不来时恢复旧 host 与旧设置。

        整个操作在后台调用方的线程里完成;请求线程只查询任务状态。

        Args:
            new_root: 要切换到的库根目录(迁移目标或接管目录)。

        Returns:
            None

        Raises:
            RuntimeError: 服务已停止,或新库启动失败且旧库已尝试回滚。

        复杂度:
            时间 O(构建并启动一个 HTTP 服务),空间 O(1)。
        """
        target = Path(new_root)
        with self._switch_lock:
            if self._stopped:
                raise RuntimeError("服务已停止,不能切换库位置")
            old_host = self._require_host()
            old_root = Path(old_host.library_root)
            if _same_path(old_root, target):
                return
            old_port = old_host.port
            old_settings = self._settings["current"]
            self._merge_live_history(old_host)
            # 先构建:装配失败(游戏目录/库路径问题)时旧服务毫发无损。
            new_host = self._build_host(target)
            new_host.port = old_port
            next_settings = dataclasses.replace(
                old_settings, library_root=str(target)
            )
            # 先落盘:设置写不进去就当作切换失败,旧服务继续。
            save_settings(next_settings)
            self._settings["current"] = next_settings
            old_advertiser = getattr(old_host, "advertiser", None)
            if old_advertiser is not None:
                old_advertiser.stop()
            old_game_update = getattr(old_host, "game_update", None)
            if old_game_update is not None:
                # 旧库的后台检查循环必须停掉，否则切库后它还会定时更新旧库。
                old_game_update.stop_background_check()
            old_host.stop()
            try:
                new_host.start()
            except OSError as exc:
                # 绑定成功但线程创建失败等半启动状态也要收掉,否则旧库抢不回端口。
                new_host.stop()
                self._settings["current"] = old_settings
                try:
                    save_settings(old_settings)
                except OSError as save_exc:
                    get_logger("host").error(
                        "回滚设置文件失败,设置可能仍指向新库: %s", save_exc
                    )
                self._restore_host(old_host, old_port, old_settings)
                raise RuntimeError(f"新库服务启动失败: {exc}") from exc
            self._host = new_host
            self.readonly_port = new_host.port
            self.url = f"http://127.0.0.1:{self.readonly_port}/"
            self._apply_callbacks(new_host)
            advertiser = getattr(new_host, "advertiser", None)
            if advertiser is not None:
                advertiser.update(
                    new_host.port, next_settings.lan_enabled, next_settings.lan_address
                )
            get_logger("host").info("库位置切换完成: %s", target)

    # --- 内部:构建 host -------------------------------------------------------

    def _require_host(self) -> LibraryHost:
        """返回当前 host;未装配时抛 :class:`RuntimeError`。"""
        if self._host is None:
            raise RuntimeError("服务尚未装配")
        return self._host

    def _load_history(self, settings: Settings) -> list[dict]:
        """启动读回任务历史,按保留期清理并压缩日志。

        Args:
            settings: 当前设置(读 ``task_retention_days``)。

        Returns:
            list[dict]: 清理后的历史快照(启动序)。

        复杂度:
            时间/空间 O(历史条数)。
        """
        history = load_journal()
        retained = prune_history(
            history,
            retention_seconds=settings.task_retention_days * 24 * 3600.0,
        )
        if len(retained) > TASK_HISTORY_LIMIT:
            retained = retained[-TASK_HISTORY_LIMIT:]
        if len(retained) != len(history):
            # 只在确实裁掉记录时重写,避免每次启动都改文件时间。
            self._journal.rewrite(retained)
        return retained

    def _build_host(self, library_root: Path) -> LibraryHost:
        """按当前设置装配一个未启动的 host(共享日志/历史/凭证/存储服务)。

        Args:
            library_root: 要服务的库根。

        Returns:
            LibraryHost: 已装配、未启动的服务(调用方负责 ``start``)。

        复杂度:
            时间 O(1)(任务历史已提前读回),空间 O(1)。
        """
        settings = self._settings["current"]
        journal = self._journal
        history = self._history

        def prune_records(removed, remaining) -> None:
            """任务清理后压缩日志,并同步共享历史。"""
            removed_ids = {record.id for record in removed}
            live = [record.to_wire() for record in remaining]
            live_ids = {doc["id"] for doc in live}
            with self._history_lock:
                kept = [
                    doc for doc in history
                    if doc.get("id") not in removed_ids and doc.get("id") not in live_ids
                ]
                history[:] = kept + live
                journal.rewrite(history)

        def reader() -> Settings:
            """读当前设置(内存快照;落盘后立即反映)。"""
            return self._settings["current"]

        def applier(next_settings: Settings) -> Settings:
            """落盘并应用新设置(见 :meth:`_apply_settings`)。"""
            return self._apply_settings(next_settings)

        host: LibraryHost = LibraryHost(
            library_root,
            self._viewer_root,
            games_root=self._games_root,
            vendor_root=self._vendor_root,
            auth=self._auth,
            tasks=TaskManager(
                make_runner(
                    library_root=Path(library_root).resolve(),
                    cache_dir=self._cache_dir,
                    index_path=self._index_path,
                    games_root=self._games_root.resolve(),
                    cdn=self._cdn,
                    opener=self._opener,
                    prune_keep=RETAINED_INDEX_VERSIONS,
                    download_workers=lambda: self._settings["current"].download_workers,
                    plugins=self._plugins,
                ),
                on_record=journal.append,
                log_store=self._task_logs,
                on_prune=prune_records,
                finished_retention=settings.task_retention_days * 24 * 3600.0,
            ),
            task_history=history,
            log_reader=lambda limit: logs.tail(limit),
            allowed_games=discover_game_ids(self._games_root, plugins=self._plugins),
            verify_fn=make_verify_fn(Path(library_root).resolve()),
            uninstall_fn=make_uninstall_fn(Path(library_root).resolve()),
            apps_reader=lambda: list_apps(
                host.library_root,
                self._games_root,
                plugins=self._plugins,
            ),
            install_fn=lambda game: start_install(host, game),
            pick_path_fn=pick_path,
            settings_reader=reader,
            settings_applier=applier,
            version=APP_VERSION,
            plugins=self._plugins,
            plugin_repository=self._plugin_repository,
            download_index_path=(
                (lambda game: Path(self._index_path))
                if self._index_path is not None
                else (lambda game: default_index_path(game))
            ),
            port=settings.port or 0,
            lan_enabled=settings.lan_enabled,
            lan_address=settings.lan_address,
            library_location=self._location,
            library_cleanup=self._cleanup,
            repair=self._repair,
        )
        # 多个 host 共享同一份历史列表:旧 host 的清理/新 host 的合并都写回这里。
        host.task_history = history
        host.app_update = AppUpdateService(
            data_root=writable_root(),
            opener=self._update_opener,
            shutdown=self._request_shutdown,
        )
        host.translation_source = TranslationSourceService(
            data_root=writable_root(),
            opener=self._update_opener,
        )
        host.game_update = GameUpdateCenter(
            library_root=Path(library_root).resolve(),
            games_root=self._games_root.resolve(),
            tasks=host.tasks,
            cdn=self._cdn,
            opener=self._opener,
            plugins=self._plugins,
        )
        host.advertiser = Advertiser(
            settings.port or 0,
            settings.lan_enabled,
            settings.lan_address,
            short_id=library_short_id(library_root),
        )
        self._apply_callbacks(host)
        return host

    def _apply_callbacks(self, host: LibraryHost) -> None:
        """把 launcher 保存的 CLI 回调复制到 host 上。

        Args:
            host: 目标 host。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        host.activate_fn = self._activate_fn
        host.request_shutdown_fn = self._request_shutdown_fn
        host.diagnostics_fn = self._diagnostics_fn

    def _update_proxy(self) -> str:
        """返回当前生效的更新代理地址。

        ``auto`` 每次请求时重读系统代理(开着 VPN 时无需重启),``manual``
        用设置里填写的地址,``off`` 强制直连。

        Returns:
            str: 代理地址;空串表示直连。

        复杂度:
            时间 O(读取系统设置),空间 O(地址长度)。
        """
        settings = self._settings["current"]
        if settings.proxy_mode == "manual":
            return settings.proxy_url
        if settings.proxy_mode == "off":
            return ""
        return system_proxy()

    def _request_shutdown(self) -> None:
        """程序更新安装前调用 CLI 注入的退出回调(未注入时无操作)。"""
        callback = self._request_shutdown_fn
        if callable(callback):
            callback()

    def _merge_live_history(self, host: LibraryHost) -> None:
        """把 host 内存里的活任务快照并入共享历史(同 id 以新快照为准)。

        Args:
            host: 即将停止的 host。

        Returns:
            None

        复杂度:
            时间 O(任务数),空间 O(任务数)。
        """
        tasks = getattr(host, "tasks", None)
        if tasks is None:
            return
        live = [record.to_wire() for record in tasks.list()]
        with self._history_lock:
            by_id = {doc.get("id"): doc for doc in self._history}
            order = [doc.get("id") for doc in self._history]
            for doc in live:
                task_id = doc.get("id")
                if task_id not in by_id:
                    order.append(task_id)
                by_id[task_id] = doc
            self._history[:] = [by_id[task_id] for task_id in order]

    def _restore_host(
        self, old_host: LibraryHost, old_port: int, old_settings: Settings
    ) -> None:
        """新 host 启动失败时把旧 host 重新拉起来(尽力而为)。

        Args:
            old_host: 已停止的旧 host。
            old_port: 旧的实际监听端口。
            old_settings: 旧设置。

        Returns:
            None

        复杂度:
            时间 O(启动一个 HTTP 服务),空间 O(1)。
        """
        old_host.lan_enabled = old_settings.lan_enabled
        old_host.lan_address = old_settings.lan_address
        old_host.port = old_port
        try:
            old_host.start()
        except OSError as exc:
            get_logger("host").error("回滚旧库服务失败: %s", exc)
            return
        old_game_update = getattr(old_host, "game_update", None)
        if old_game_update is not None:
            # 切库时已停掉旧库的后台检查；回滚成功后要重新拉起。
            old_game_update.start_background_check()
        self._host = old_host
        self.readonly_port = old_host.port
        self.url = f"http://127.0.0.1:{self.readonly_port}/"
        old_host.advertiser = Advertiser(
            old_host.port,
            old_settings.lan_enabled,
            old_settings.lan_address,
            short_id=library_short_id(old_host.library_root),
        )
        old_host.advertiser.update(
            old_host.port, old_settings.lan_enabled, old_settings.lan_address
        )
        get_logger("host").warning("新库启动失败,已回滚到旧库: %s", old_host.library_root)

    # --- 内部:设置应用 -------------------------------------------------------

    def _apply_settings(self, next_settings: Settings) -> Settings:
        """落盘并应用新设置:绑定相关字段即时生效,保留期改运行中任务管理器。

        Args:
            next_settings: 合并校验后的新设置。

        Returns:
            Settings: 应用后的设置。

        Raises:
            OSError: 落盘或重绑失败(重绑失败已回滚到旧端口)。

        复杂度:
            时间 O(1)(端口变化时 O(重新绑定)),空间 O(1)。
        """
        with self._switch_lock:
            old = self._settings["current"]
            save_settings(next_settings)
            self._settings["current"] = next_settings
            host = self._host
            if host is None:
                return next_settings
            host.lan_enabled = next_settings.lan_enabled
            host.lan_address = next_settings.lan_address
            if host.tasks is not None:
                # 设置页改保留天数后立即生效,不必等下一次任务或重启。
                retention = next_settings.task_retention_days * 24 * 3600.0
                host.tasks.set_retention(retention)
                # 历史记录不归 TaskManager 管,改期时一并按新保留期裁掉。
                self._prune_history(retention)
            if (next_settings.port, next_settings.lan_enabled) != (
                old.port,
                old.lan_enabled,
            ):
                self._restart_listener(host, old)
            advertiser = getattr(host, "advertiser", None)
            if advertiser is not None:
                advertiser.update(host.port, host.lan_enabled, host.lan_address)
            return next_settings

    def _restart_listener(self, host: LibraryHost, old: Settings) -> None:
        """换端口/绑定重建监听线程;失败回滚旧值重绑,服务保持可用。

        Args:
            host: 当前 host。
            old: 旧设置(失败回滚用)。

        Returns:
            None

        Raises:
            OSError: 新旧端口都绑不上(极少见;异常原样上抛)。

        复杂度:
            时间 O(一个请求的处理时间),空间 O(1)。
        """
        with self._switch_lock:
            host.stop()
            try:
                host.port = self._settings["current"].port or 0
                host.start()
            except OSError:
                self._settings["current"] = old
                host.lan_enabled = old.lan_enabled
                host.lan_address = old.lan_address
                host.port = old.port
                host.start()
                advertiser = getattr(host, "advertiser", None)
                if advertiser is not None:
                    advertiser.update(host.port, host.lan_enabled, host.lan_address)
                raise
            self.readonly_port = host.port
            self.url = f"http://127.0.0.1:{self.readonly_port}/"


def _same_path(left: Path, right: Path) -> bool:
    """判断两个路径是否指向同一位置(解析链接,统一大小写)。

    Args:
        left: 路径一。
        right: 路径二。

    Returns:
        bool: 同一位置为 ``True``。

    复杂度:
        时间/空间 O(路径长度)。
    """
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(
        os.path.realpath(right)
    )


def library_short_id(library_root) -> str:
    """取库身份短码(mDNS 实例名用;读不到为空,不影响广播)。

    Args:
        library_root: 库根目录。

    Returns:
        str: ``library_id`` 前 8 位;库标记缺失或损坏时为空串。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    try:
        mark = read_library(library_root)
    except (OSError, ValueError, LibraryMarkError, IncompatibleLibrary):
        return ""
    return mark.library_id[:8] if mark is not None else ""


def launch(
    library_root, viewer_root, games_root, *, cache_dir=None, index_path=None,
    vendor_root=None, cdn=None, opener=None, open_browser=True, readonly_port=None,
    dev_plugin_dirs=None,
) -> Launcher:
    """启动单进程观看服务(任务队列内嵌),按开关打开浏览器。

    监听端口三态(``readonly_port``):``None`` = 用设置文件的端口
    (:mod:`host.settings`,缺省 10721);``0`` = 系统分配临时端口(测试);
    正整数 = 显式覆盖(CLI ``--port``)。首次启动(设置文件不存在)落盘缺省。

    Args:
        library_root: 库根目录。
        viewer_root: 观看层静态资源根。
        games_root: 游戏注册目录。
        vendor_root: 本机第三方运行时根目录;``None`` 表示不提供运行时。
        cache_dir: bundle 缓存,``None`` 时按任务的游戏取
            :func:`collector.paths.default_cache_dir`。
        index_path: 下载索引,``None`` 时按任务的游戏取
            :func:`collector.paths.default_index_path`。
        cdn: 可选 CDN 根地址(``None`` 由游戏模块解析)。
        opener: 可注入的 urllib opener(测试离线用)。``None`` 时程序与插件更新按
            代理设置选出口,其它外部请求保持直连。
        open_browser: 启动后是否打开主页。
        readonly_port: 端口三态(见上;默认 ``None`` = 用设置)。
        dev_plugin_dirs: 未打包的开发插件仓目录，可重复；仅开发用。

    Returns:
        Launcher: 服务生命周期持有者。

    Raises:
        OSError: 端口绑定、浏览器启动失败。

    复杂度:
        时间 O(1)(任务在后台线程执行)。
    """
    logs.setup_logging()
    settings = load_settings()
    if readonly_port is not None:
        settings.port = int(readonly_port)
    if not settings_path().is_file():
        save_settings(settings)
    launcher = Launcher(
        library_root,
        viewer_root,
        games_root,
        settings=settings,
        vendor_root=vendor_root,
        cache_dir=cache_dir,
        index_path=index_path,
        cdn=cdn,
        opener=opener,
        dev_plugin_dirs=dev_plugin_dirs,
    )
    try:
        launcher.start()
        host = launcher._host
        assert host is not None
        # 配置了更新源就在启动时读一次 GitHub;结果落到状态里,不阻塞启动。
        if getattr(host, "app_update", None) is not None:
            host.app_update.start_background_check()
        # 每次启动都检查三游戏官方版本;有更新时在后台自动执行基础资料更新。
        if getattr(host, "game_update", None) is not None:
            host.game_update.start_background_check()
        if open_browser:
            webbrowser.open(launcher.url)
        return launcher
    except BaseException:
        launcher.stop()
        raise
