"""游戏资源更新检查、任务启动与索引回滚服务。"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from collector.tasks import DuplicateTaskError
from collector.wizard import discover_game_ids, validate_payload
from core.game_update_contract import (
    UpdateContext,
    UpdateProvider,
)
from core.game_update_contract import (
    base_item as _base_item,
)
from core.game_update_contract import (
    estimate_update_bytes as _estimate_update_bytes,  # noqa: F401 - 兼容旧测试导入面
)
from core.game_update_contract import (
    readable_error as _readable_error,
)
from core.game_update_contract import (
    short_version as _short_version,
)
from core.library import manifest as library_manifest
from core.library.schema import SCHEMA, GenerationIndex, IncompatibleLibrary
from core.registry import load_update_providers
from core.timeutil import utc_now as _utc_now
from host import update_checks
from host.registry import build_registry

_GENERATION_RE = re.compile(r"g(\d+)\Z")
_ACTIVE_TASK_STATES = frozenset({"PENDING", "RUNNING"})


class GameUpdateError(RuntimeError):
    """更新操作失败，并携带供 HTTP 层映射的状态码。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = int(status)


class GameUpdateCenter:
    """生成游戏更新状态，并通过已有任务队列执行更新或回滚。"""

    def __init__(
        self,
        *,
        library_root: str | Path,
        games_root: str | Path,
        tasks: Any,
        cdn: str | None = None,
        opener: Any | None = None,
        cache_seconds: int | float = 600,
        network_timeout: int | float = 8,
        plugins: Any | None = None,
    ) -> None:
        self.library_root = Path(library_root)
        self.games_root = Path(games_root)
        self.tasks = tasks
        self.cdn = cdn
        self.opener = opener
        self.plugins = plugins
        self.cache_seconds = max(0.0, float(cache_seconds))
        self.network_timeout = max(1.0, float(network_timeout))
        self._cached_check: dict[str, Any] | None = None
        self._cached_at = 0.0
        self._update_providers: dict[str, UpdateProvider] | None = None
        # 启动后台检查与 HTTP 请求可能同时进来:同一时刻只允许一次网络检查。
        self._check_lock = threading.Lock()
        self._background_thread: threading.Thread | None = None
        #: 后台自动检查间隔；服务长期运行时也要发现官方清单与资源更新。
        self.background_interval = 6 * 60 * 60
        self._background_stop = threading.Event()
        self._background_state: dict[str, Any] = {
            "running": False,
            "startedAt": "",
            "finishedAt": "",
            "refreshed": [],
            "started": [],
            "errors": [],
        }

    def invalidate(self) -> None:
        """清掉插件变更后可能过期的更新状态与 provider 缓存。

        插件安装、更新或移除后，更新入口与版本状态都可能变化；下一次
        ``check`` 必须重新载入 provider 并向官方检查，不能继续用旧结果。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self._cached_check = None
        self._cached_at = 0.0
        self._update_providers = None

    def _providers(self) -> dict[str, UpdateProvider]:
        """载入并缓存 ``games/index.json`` 声明的更新 provider。"""
        if self._update_providers is None:
            try:
                self._update_providers = load_update_providers(
                    self.games_root,
                    plugins=self.plugins,
                )
            except (OSError, ValueError, TypeError, ImportError) as exc:
                raise GameUpdateError(500, f"读取游戏更新契约失败：{exc}") from None
        return self._update_providers

    def check(self, *, force: bool = False) -> dict[str, Any]:
        """读取各已安装游戏的版本状态；不排队等待正在进行的检查。

        强制检查可能下载几十 MB 官方清单并持续数分钟。这里用非阻塞锁：
        已有检查在跑时直接返回上一次结果并标记 ``busy``，避免页面轮询
        和检查请求一起卡住。
        """
        if self._check_lock.acquire(blocking=False):
            try:
                doc = self._check_unlocked(force=force)
            finally:
                self._check_lock.release()
        else:
            doc = (
                copy.deepcopy(self._cached_check)
                if self._cached_check is not None
                else {"games": [], "checkedAt": _utc_now()}
            )
            doc["busy"] = True
        doc["background"] = copy.deepcopy(self._background_state)
        return doc

    def _check_unlocked(self, *, force: bool = False) -> dict[str, Any]:
        """实际执行检查;调用方必须持有 :attr:`_check_lock`。"""
        now_monotonic = time.monotonic()
        if (
            not force
            and self._cached_check is not None
            and self.cache_seconds > 0
            and now_monotonic - self._cached_at < self.cache_seconds
        ):
            return copy.deepcopy(self._cached_check)

        try:
            registry = build_registry(
                self.games_root,
                self.library_root,
                plugins=self.plugins,
            )
        except (OSError, ValueError, TypeError) as exc:
            raise GameUpdateError(500, f"读取游戏注册表失败：{exc}") from None

        checked_at = _utc_now()
        providers = self._providers()
        games = registry.get("games")
        games = games if isinstance(games, list) else []
        installed = registry.get("installed")
        installed = installed if isinstance(installed, Mapping) else {}
        library_error = registry.get("libraryError")
        results: list[dict[str, Any]] = []

        for game_info in games:
            if not isinstance(game_info, Mapping):
                continue
            game = game_info.get("id")
            if not isinstance(game, str) or not game:
                continue
            name = game_info.get("name")
            name = name if isinstance(name, str) else game
            pointer = installed.get(game)
            pointer = pointer if isinstance(pointer, Mapping) else None
            metadata_only = pointer is not None and pointer.get("metadata") is True
            current_version = _short_version(
                pointer.get("source_asset_version") if pointer is not None else ""
            )
            provider = providers.get(game)

            if library_error:
                item = _base_item(
                    game, name, pointer is not None, "unknown", checked_at,
                    current_version=current_version,
                    title="无法检查更新",
                    reason=f"资源库清单不可用：{library_error}",
                )
            elif pointer is None:
                item = _base_item(
                    game, name, False, "not-installed", checked_at,
                    title="资源未下载",
                    reason="插件已安装，但本机还没有这个游戏的资源。",
                )
            elif provider is not None:
                # 保留实例级 checker 替换点，便于旧调用方与测试注入检查器。
                checker = getattr(self, f"_check_{game}", None)
                if checker is not None:
                    item = checker(name, pointer, checked_at, refresh=force)
                else:
                    item = provider.check(
                        UpdateContext(
                            game=game,
                            name=name,
                            pointer=pointer,
                            checked_at=checked_at,
                            refresh=force,
                            library_root=self.library_root,
                            index_path=update_checks.default_index_path(game),
                            catalog_cache_root=update_checks.default_catalog_cache_root(
                                game
                            ),
                            cdn=self.cdn,
                            opener=self.opener,
                            network_timeout=self.network_timeout,
                        )
                    )
                if metadata_only:
                    # 只有目录快照时仍按官方版本检查：快照可能落后于官方，
                    # 基础资料更新会把新角色与新剧情先刷进总览。installed 保持
                    # False，更新坞继续给按需下载与下载全部资源入口；light
                    # 发布真实代际后由清单指针自然变为已安装。
                    item = copy.deepcopy(item)
                    item["installed"] = False
            elif metadata_only:
                item = _base_item(
                    game, name, False, "not-installed", checked_at,
                    title="资源未下载",
                    reason="插件已安装，但本机只有目录快照；素材还没有下载。",
                )
            else:
                item = _base_item(
                    game,
                    name,
                    True,
                    "unsupported",
                    checked_at,
                    current_version=current_version,
                    title="暂不支持更新",
                    reason="该游戏暂不支持通用更新",
                )
            if pointer is not None and not metadata_only:
                generation = pointer.get("generation")
                item["rollbackAvailable"] = self._has_previous_index(
                    game, generation if isinstance(generation, str) else ""
                )
            else:
                item["rollbackAvailable"] = False
            item["modes"] = (
                [
                    {"id": mode.id, "label": mode.label, "description": mode.description}
                    for mode in provider.modes
                ]
                if provider is not None
                else []
            )
            uses_manifest = bool(provider is not None and provider.uses_manifest)
            manifest_version = (
                update_checks._download_manifest_version(game) if uses_manifest else ""
            )
            installed_version = (
                pointer.get("source_asset_version") if pointer is not None else ""
            )
            item["manifestVersion"] = _short_version(manifest_version)
            # 旧清单可能资源版本相同、条目投影却是旧的（例如新角色剧情脚本
            # 没被收进清单）。规则版本落后同样要提示重建，不能只看版本号。
            manifest_rules = (
                update_checks._download_manifest_rules_version(game)
                if uses_manifest
                else None
            )
            expected_rules = provider.manifest_rules_version if provider is not None else None
            rules_stale = (
                uses_manifest
                and expected_rules is not None
                and manifest_rules != expected_rules
            )
            # 已安装却没有下载清单也算陈旧：先给用户一个补清单的入口，而不是
            # 只显示「资源是新版」却没有可点的动作。
            item["manifestStale"] = bool(
                pointer is not None
                and uses_manifest
                and (
                    rules_stale
                    or not manifest_version
                    or (
                        isinstance(installed_version, str)
                        and installed_version
                        and manifest_version != installed_version
                    )
                )
            )
            item["canRefreshManifest"] = bool(
                uses_manifest and pointer is not None
            )
            results.append(item)

        result = {"games": results, "checkedAt": checked_at}
        self._cached_check = copy.deepcopy(result)
        self._cached_at = now_monotonic
        return result

    def apply(self, game: str, mode: str | None = None, *, background: bool = False) -> str:
        """校验更新状态后，按更新范围把任务加入现有任务队列。

        Args:
            game: 游戏 id。
            mode: 更新范围;省略时使用该游戏的首个可用范围。
            background: 是否为后台自动发起的更新。后台任务会在同游戏有
                用户任务提交时让位,避免长更新挡住导入。

        Returns:
            str: 新任务 id。
        """
        _registry, _game_info, pointer = self._registered_game(game)
        if pointer is None:
            raise GameUpdateError(409, "尚未安装")
        # 只有目录快照（metadata 代际）时也允许基础资料更新：它以快照代际为
        # 基底刷新下载清单并只采总览所需的最小资源，发布真实代际后自动更新
        # 与按需下载入口照常工作，不再要求先下载完整资源。
        provider = self._providers().get(game)
        mode_specs = provider.modes if provider is not None else ()
        allowed_modes = {spec.id for spec in mode_specs}
        if mode is None:
            mode = mode_specs[0].id if mode_specs else None
        if not isinstance(mode, str) or mode not in allowed_modes:
            raise GameUpdateError(409, "该游戏不支持这个更新范围")
        self._refuse_if_running(game)
        if self.tasks is None:
            raise GameUpdateError(503, "当前实例未装配任务队列")

        check_doc = self.check()
        item = next(
            (
                row
                for row in check_doc.get("games", [])
                if isinstance(row, Mapping) and row.get("id") == game
            ),
            None,
        )
        if item is None:
            raise GameUpdateError(409, "无法取得该游戏的更新状态")
        # 完整资源与基础资料都是显式的补全动作:版本已是最新时也允许重新执行,
        # 任务本身幂等(刷新下载清单、只下载缺失条目、重建派生),界面用它给
        # 已是最新的库补齐缺失的基础资料;有更新但本机 catalog 缺失时仍拒绝,
        # 免得起一个必然失败的任务。
        if item.get("state") != "current" and (
            item.get("state") != "available" or item.get("applyable") is not True
        ):
            reason = item.get("reason")
            if not isinstance(reason, str) or not reason:
                reason = "该游戏暂时不能更新"
            raise GameUpdateError(409, reason)

        payload = self._update_payload(game, mode)
        try:
            allowed_games = discover_game_ids(self.games_root, plugins=self.plugins)
            normalized = validate_payload(payload, allowed_games)
        except (OSError, TypeError, ValueError) as exc:
            raise GameUpdateError(400, f"更新任务参数无效：{exc}") from None
        try:
            return str(self.tasks.start(normalized, background=background))
        except DuplicateTaskError as exc:
            raise GameUpdateError(409, str(exc)) from None
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise GameUpdateError(409, f"无法启动更新任务：{exc}") from None

    def _update_payload(self, game: str, mode: str) -> dict[str, Any]:
        """按游戏与范围构造任务 payload(唯一来源,避免分支里各写一份)。"""
        payload: dict[str, Any] = {
            "game": game,
            "action": "update",
            "update_mode": mode,
            "limit": 0,
            "quality": "all",
            "layer": "all",
            "allow_version_change": True,
        }
        if mode == "full":
            return payload
        provider = self._providers().get(game)
        if provider is None:
            raise GameUpdateError(409, "该游戏暂不支持通用更新")
        payload.update(copy.deepcopy(dict(provider.light_payload)))
        return payload

    def refresh_manifest(self, game: str) -> str:
        """只刷新官方下载清单，不下载资源。

        资源库与下载清单分别落盘：库可能已经装了新版，清单还停在上一版。
        这里给清单单独一条任务通道，不再要求用户跑一次完整更新顺带刷新。

        Args:
            game: 游戏 id。

        Returns:
            str: 新任务 id。

        Raises:
            GameUpdateError: 游戏未安装、不使用下载清单，或已有任务在跑。
        """
        _registry, _game_info, pointer = self._registered_game(game)
        if pointer is None:
            raise GameUpdateError(409, "尚未安装")
        provider = self._providers().get(game)
        if provider is None or not provider.uses_manifest:
            raise GameUpdateError(409, "该游戏不使用下载清单")
        self._refuse_if_running(game)
        if self.tasks is None:
            raise GameUpdateError(503, "当前实例未装配任务队列")
        payload = {"game": game, "action": "refresh_index"}
        try:
            normalized = validate_payload(
                payload,
                discover_game_ids(self.games_root, plugins=self.plugins),
            )
        except (OSError, TypeError, ValueError) as exc:
            raise GameUpdateError(400, f"刷新清单参数无效：{exc}") from None
        try:
            return str(self.tasks.start(normalized))
        except DuplicateTaskError as exc:
            raise GameUpdateError(409, str(exc)) from None
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise GameUpdateError(409, f"无法启动刷新任务：{exc}") from None

    def rollback(self, game: str) -> dict[str, Any]:
        """把已安装游戏的指针切回编号更小的最大可用索引。"""
        _registry, _game_info, pointer = self._registered_game(game)
        if pointer is None:
            raise GameUpdateError(409, "尚未安装")
        self._refuse_if_running(game)

        try:
            current_manifest = library_manifest.read_manifest(self.library_root)
        except (OSError, ValueError, TypeError, IncompatibleLibrary) as exc:
            raise _manifest_error("读取资源库清单失败", exc) from None
        if current_manifest is None:
            raise GameUpdateError(409, "尚未安装")
        current = next(
            (entry for entry in current_manifest.games if entry.id == game),
            None,
        )
        if current is None:
            raise GameUpdateError(409, "尚未安装")

        match = _GENERATION_RE.fullmatch(current.generation)
        if match is None:
            raise GameUpdateError(409, f"当前代际编号无效：{current.generation!r}")
        current_number = int(match.group(1))

        target = self._find_previous_index(game, current_number)
        if target is None:
            raise GameUpdateError(409, "没有可回滚的上一版")
        generation, index, layout, path = target
        _validate_index_identity(index, game, generation, path.name)

        try:
            if layout == "new":
                relative_path = f"{game}/index/{generation}.json"
                library_manifest.commit(
                    self.library_root,
                    game,
                    generation=generation,
                    index_path=relative_path,
                    index=index,
                )
            else:
                library_manifest.activate(self.library_root, game, generation, index)
        except (OSError, ValueError, TypeError, IncompatibleLibrary) as exc:
            raise _manifest_error("切换回滚指针失败", exc) from None

        return {
            "ok": True,
            "id": game,
            "generation": generation,
            "previousGeneration": current.generation,
            "entryCount": len(index.entries),
        }

    # --- 启动后台检查 ----------------------------------------------------------

    def start_background_check(self) -> None:
        """启动后台检查循环，定期检查官方版本并自动更新基础资料。

        与程序更新检查同一模式:立即返回,不阻塞启动;版本有更新或下载清单
        陈旧的游戏会自动启动 ``light`` 任务(角色头像、名字与剧情列表),
        完整资源仍由用户手动下载。网络错误写进 :attr:`_background_state`,
        不向线程外抛。已有循环在跑时直接返回。

        Returns:
            None

        复杂度:
            时间 O(1),网络与磁盘工作在守护线程里完成。
        """
        thread = self._background_thread
        if thread is not None and thread.is_alive():
            return
        # 每个循环持有自己的停止事件。旧循环可能还卡在一次网络检查里，
        # 这里不能复用并清除同一个事件，否则旧线程醒来后会继续跑。
        stop = threading.Event()
        self._background_stop = stop
        thread = threading.Thread(
            target=self._background_loop,
            args=(stop,),
            name="game-update-check",
            daemon=True,
        )
        self._background_thread = thread
        thread.start()

    def stop_background_check(self) -> None:
        """通知后台检查循环退出；不等待正在进行的网络检查。

        服务停止或切换存储根时调用。线程是守护线程，网络请求的剩余部分不会
        阻止进程退出；这里只缩短 join 时间，避免关闭页面被远端超时拖住。
        """
        self._background_stop.set()
        thread = self._background_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._background_thread = None

    def _background_loop(self, stop: threading.Event) -> None:
        """按间隔重复后台检查；收到本循环的停止信号后退出。"""
        while not stop.is_set():
            self._background_check()
            if stop.wait(self.background_interval):
                return

    def _background_check(self) -> None:
        """后台检查主体:检查版本,并对有更新的游戏自动启动基础资料更新。"""
        self._background_state = {
            "running": True,
            "startedAt": _utc_now(),
            "finishedAt": "",
            "refreshed": [],
            "started": [],
            "errors": [],
        }
        started: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        try:
            # 后台线程要完整跑一次检查；这里显式等锁，不能走 check() 的
            # 非阻塞路径（那会在别的检查进行时直接拿旧结果跳过本次刷新）。
            with self._check_lock:
                doc = self._check_unlocked(force=True)
            providers = self._providers()
        except Exception as exc:
            self._background_state.update({
                "running": False,
                "finishedAt": _utc_now(),
                "errors": [{"game": "", "message": _readable_error(exc)}],
            })
            return
        for item in doc.get("games", []):
            if not isinstance(item, Mapping):
                continue
            game = item.get("id")
            if not isinstance(game, str) or not game:
                continue
            provider = providers.get(game)
            if provider is None:
                continue
            version_update = (
                item.get("state") == "available"
                and item.get("applyable") is True
            )
            # 资源版本相同但清单投影规则或官方条目变了时，state 仍是 current；
            # 这种情况也要自动重建清单并跑一次基础资料，否则新角色/新章节
            # 只会在用户手动点“更新下载清单”后才出现。
            projection_stale = (
                item.get("manifestStale") is True
                and bool(provider.uses_manifest)
            )
            if not version_update and not projection_stale:
                continue
            if self._has_active_task(game):
                # 用户已经在跑别的任务时不要插队；本次启动保持原任务。
                continue
            if self.tasks is None:
                # 没有任务队列时退化为只刷新下载清单，至少让资源下载入口可用。
                # 不支持下载清单的游戏只能等任务队列可用后自动更新。
                if not provider.uses_manifest:
                    continue
                try:
                    conclusion = self._refresh_manifest(game)
                except Exception as exc:
                    errors.append({"game": game, "message": _readable_error(exc)})
                else:
                    started.append({
                        "game": game, "mode": "refresh-manifest",
                        "conclusion": conclusion,
                    })
                continue
            try:
                task_id = self.apply(game, "light", background=True)
            except GameUpdateError as exc:
                errors.append({"game": game, "message": _readable_error(exc)})
            except Exception as exc:
                errors.append({"game": game, "message": _readable_error(exc)})
            else:
                started.append({
                    "game": game,
                    "task": task_id,
                    "mode": "light",
                    "reason": "version" if version_update else "manifest-stale",
                })
        self._background_state.update({
            "running": False,
            "finishedAt": _utc_now(),
            # 保留旧字段名给已发布的前端：这里记录本次自动启动的基础资料更新。
            "refreshed": started,
            "started": started,
            "errors": errors,
        })

    def _refresh_manifest(self, game: str) -> str:
        """按游戏重建官方下载清单(后台检查专用)。"""
        from collector.wizard import refresh_index_manifest

        provider = self._providers().get(game)
        cdn = self.cdn or (
            provider.default_manifest_cdn() if provider is not None else ""
        )
        cache_root = update_checks.default_catalog_cache_root(game)
        index_path = update_checks.default_index_path(game)
        return refresh_index_manifest(
            game,
            cdn,
            cache_root,
            index_path,
            opener=self.opener,
            library_root=self.library_root,
            games_root=self.games_root,
            plugins=self.plugins,
        )

    def _registered_game(
        self, game: str
    ) -> tuple[dict[str, Any], Mapping[str, Any], Mapping[str, Any] | None]:
        """检查游戏是否注册，并从注册表取得已安装指针。"""
        try:
            registry = build_registry(
                self.games_root,
                self.library_root,
                plugins=self.plugins,
            )
        except (OSError, ValueError, TypeError) as exc:
            raise GameUpdateError(500, f"读取游戏注册表失败：{exc}") from None
        game_info = next(
            (
                item
                for item in registry.get("games", [])
                if isinstance(item, Mapping) and item.get("id") == game
            ),
            None,
        )
        if game_info is None:
            raise GameUpdateError(400, "未注册游戏")
        if registry.get("libraryError"):
            raise GameUpdateError(
                409, f"资源库清单不可用，无法确认安装状态：{registry['libraryError']}"
            )
        installed = registry.get("installed")
        pointer = installed.get(game) if isinstance(installed, Mapping) else None
        if not isinstance(pointer, Mapping):
            pointer = None
        return registry, game_info, pointer

    def _refuse_if_running(self, game: str) -> None:
        """同一游戏有待执行或运行中任务时拒绝新的写操作。"""
        if self._has_active_task(game):
            raise GameUpdateError(409, "该游戏已有采集任务在跑")

    def _has_active_task(self, game: str) -> bool:
        """判断某游戏是否有等待中或运行中的任务。"""
        if self.tasks is None:
            return False
        for record in self.tasks.list():
            if getattr(record, "game", None) != game:
                continue
            state = getattr(record, "state", None)
            state_name = getattr(state, "name", None)
            state_value = getattr(state, "value", state)
            candidates = {
                str(value).upper() for value in (state_name, state_value)
                if value is not None
            }
            if candidates & _ACTIVE_TASK_STATES:
                return True
        return False

    def _has_previous_index(self, game: str, generation: str) -> bool:
        """只看文件名判断是否存在更早的代际,不解析大索引。

        回滚真正切换前还会做完整解析与身份复核;这里只供界面决定是否显示
        回滚入口,避免每次检查都反序列化几十万条索引。

        Args:
            game: 游戏 id。
            generation: 当前代际,形如 ``g0066``。

        Returns:
            bool: 存在编号更小的新布局文件或旧布局目录时为 ``True``。

        复杂度:
            时间 O(索引文件数),空间 O(1)。
        """
        match = _GENERATION_RE.fullmatch(generation)
        if match is None:
            return False
        current = int(match.group(1))

        new_dir = self.library_root / game / "index"
        try:
            for child in new_dir.iterdir():
                if not child.is_file() or child.suffix != ".json":
                    continue
                candidate = _GENERATION_RE.fullmatch(child.stem)
                if candidate is not None and int(candidate.group(1)) < current:
                    return True
        except OSError:
            pass

        legacy_dir = self.library_root / "generations" / game
        try:
            for child in legacy_dir.iterdir():
                candidate = _GENERATION_RE.fullmatch(child.name)
                if (
                    candidate is not None
                    and int(candidate.group(1)) < current
                    and (child / "index.json").is_file()
                ):
                    return True
        except OSError:
            pass
        return False

    def _find_previous_index(
        self, game: str, current_number: int
    ) -> tuple[str, GenerationIndex, str, Path] | None:
        """优先读取活树索引；找不到可解析代际时再检查旧布局。"""
        parse_errors: list[tuple[Path, Exception]] = []
        new_dir = self.library_root / game / "index"
        try:
            new_paths = _generation_paths(new_dir, current_number, legacy=False)
        except OSError as exc:
            raise GameUpdateError(500, f"扫描旧版索引失败：{exc}") from None
        found = _load_highest_parseable(new_paths, "new", parse_errors)
        if found is not None:
            return found

        legacy_dir = self.library_root / "generations" / game
        try:
            legacy_paths = _generation_paths(legacy_dir, current_number, legacy=True)
        except OSError as exc:
            raise GameUpdateError(500, f"扫描旧版索引失败：{exc}") from None
        found = _load_highest_parseable(legacy_paths, "legacy", parse_errors)
        if found is not None:
            return found
        if parse_errors:
            path, parse_exc = parse_errors[0]
            raise _manifest_error(f"无法解析回滚索引 {path.name}", parse_exc) from None
        return None


def _manifest_error(message: str, exc: Exception) -> GameUpdateError:
    """把索引或指针读写错误转换为 HTTP 状态与中文说明。"""
    status = 500 if isinstance(exc, OSError) else 409
    return GameUpdateError(status, f"{message}：{_readable_error(exc)}")


def _generation_paths(directory: Path, current_number: int, *, legacy: bool) -> list[Path]:
    """返回编号早于当前代际、按数字降序排列的索引路径。"""
    if not directory.is_dir():
        return []
    candidates: list[tuple[int, Path]] = []
    for child in directory.iterdir():
        if legacy:
            match = _GENERATION_RE.fullmatch(child.name)
            path = child / "index.json"
            if not child.is_dir() or not path.is_file() or match is None:
                continue
        else:
            if not child.is_file() or child.suffix != ".json":
                continue
            match = _GENERATION_RE.fullmatch(child.stem)
            path = child
            if match is None:
                continue
        number = int(match.group(1))
        if number < current_number:
            candidates.append((number, path))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return [path for _number, path in candidates]


def _load_highest_parseable(
    paths: list[Path],
    layout: str,
    parse_errors: list[tuple[Path, Exception]],
) -> tuple[str, GenerationIndex, str, Path] | None:
    """按编号从大到小读取第一份可反序列化索引。"""
    for path in paths:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(document, Mapping):
                raise ValueError("索引 JSON 顶层必须是对象")
            index = GenerationIndex.from_dict(document)
        except OSError as exc:
            raise GameUpdateError(500, f"读取回滚索引失败：{path.name}：{_readable_error(exc)}") from None
        except (ValueError, TypeError, KeyError) as exc:
            parse_errors.append((path, exc))
            continue
        generation = path.stem if layout == "new" else path.parent.name
        return generation, index, layout, path
    return None


def _validate_index_identity(
    index: GenerationIndex, game: str, generation: str, filename: str
) -> None:
    """在切换指针前复核目标文件中的 schema、游戏和代际身份。"""
    if (index.schema, index.game, index.generation) != (SCHEMA, game, generation):
        raise GameUpdateError(409, f"回滚索引身份与文件名不一致：{filename}")
