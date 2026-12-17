"""清理残留资源的后台任务服务。

对外提供三项能力(由 ``/api/library/cleanup/*`` 暴露,仅本机可用):

- :meth:`LibraryCleanupService.start_scan` 在后台扫描库内残留并生成预览;
- :meth:`LibraryCleanupService.start_cleanup` 在用户确认后按游戏逐个清理,
  执行时在游戏锁内重新计算最新计划,不信任预览路径;
- :meth:`LibraryCleanupService.job` 返回当前/最近一次任务快照,页面刷新后
  可据此恢复状态。

清理任务运行期间冻结任务队列的新任务创建(与库迁移/接管、安全修复互斥),
活动中的任务继续运行,其所在游戏在扫描中标为 ``busy``、清理时跳过。
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.library.cleanup import (
    CLEANUP_KEEP_INDEX,
    AppliedCleanup,
    CleanupApplyError,
    CleanupError,
    apply_game_cleanup,
    apply_library_cleanup,
    discover_cleanup_games,
    plan_game_cleanup,
    plan_library_cleanup,
)
from core.library.locks import CollectionInProgressError, game_collection_lock
from core.library.manifest import read_manifest
from core.timeutil import utc_now
from host import stats as stats_module
from host.logs import get_logger

#: 清理任务运行期间冻结任务队列时展示的原因。
CLEANUP_BLOCK_REASON = "清理残留资源进行中，暂不能开始新的下载任务"

_UNSET = object()


class LibraryCleanupError(RuntimeError):
    """清理服务的显式失败(带 HTTP 状态码,由 API 层透出纯文本)。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = int(status)


def _zero_counts() -> dict[str, int]:
    """返回各类别计数全为零的初始值。"""
    return {"indexes": 0, "assets": 0, "staging": 0, "temp": 0, "dirs": 0}


def _is_active_state(state: Any) -> bool:
    """判断任务状态是否处于 pending / running。"""
    value = getattr(state, "value", state)
    return value in ("pending", "running")


def _active_task_games(manager: Any) -> set[str]:
    """返回当前有活动任务的游戏集合。"""
    if manager is None:
        return set()
    try:
        records = list(manager.list())
    except Exception:
        return set()
    games: set[str] = set()
    for record in records:
        if not _is_active_state(getattr(record, "state", None)):
            continue
        game = getattr(record, "game", None)
        if isinstance(game, str) and game:
            games.add(game)
    return games


def _has_active_tasks(manager: Any) -> bool:
    """判断任务队列里是否有任何活动任务。"""
    if manager is None:
        return False
    checker = getattr(manager, "has_active_tasks", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            pass
    if callable(getattr(manager, "list", None)):
        try:
            return any(
                _is_active_state(getattr(record, "state", None))
                for record in manager.list()
            )
        except Exception:
            return False
    return False


class LibraryCleanupService:
    """扫描并清理资源库残留文件的后台服务。

    Args:
        current_root: 返回当前运行中的库根目录。
        tasks_provider: 可选的 ``() -> TaskManager | None``,用于检查活动任务与
            清理期间冻结新任务。
        on_library_changed: 清理删除了文件或目录时的可选回调(用于失效库占用缓存)。
    """

    def __init__(
        self,
        *,
        current_root: Callable[[], Path],
        tasks_provider: Callable[[], Any] | None = None,
        on_library_changed: Callable[[], None] | None = None,
    ) -> None:
        self._current_root = current_root
        self._tasks_provider = tasks_provider
        self._on_library_changed = on_library_changed
        self._job_lock = threading.Lock()
        self._job: dict[str, Any] = self._idle_job()
        self._scan_ready: dict[str, Any] | None = None
        self._scan_root: Path | None = None
        self._blocked_tasks: Any = None

    # --- 查询 -----------------------------------------------------------------

    @staticmethod
    def _idle_job() -> dict[str, Any]:
        """构造空闲任务快照。"""
        return {
            "state": "idle",
            "kind": None,
            "startedAt": None,
            "finishedAt": None,
            "error": None,
            "scan": None,
            "result": None,
            "progress": None,
        }

    def job(self) -> dict[str, Any]:
        """返回当前/最近一次任务快照的深拷贝。"""
        with self._job_lock:
            return copy.deepcopy(self._job)

    # --- 动作 -----------------------------------------------------------------

    def start_scan(self) -> dict[str, Any]:
        """启动后台扫描并立即返回任务快照。"""
        root = Path(self._current_root())
        with self._job_lock:
            self._ensure_not_running_locked()
            manager = self._provider_manager()
            self._freeze_locked(manager)
            self._scan_ready = None
            self._scan_root = None
            self._job = {
                **self._idle_job(),
                "state": "running",
                "kind": "scan",
                "startedAt": utc_now(),
                "progress": {
                    "done": 0,
                    "total": 0,
                    "game": None,
                    "message": "正在扫描残留资源",
                },
            }
            snapshot = copy.deepcopy(self._job)
        try:
            threading.Thread(
                target=self._run_scan,
                args=(root,),
                name="library-cleanup-scan",
                daemon=True,
            ).start()
        except BaseException as exc:
            self._finish_job("failed", error=f"无法启动扫描线程: {exc}")
            raise LibraryCleanupError(500, f"无法启动扫描线程: {exc}") from exc
        return snapshot

    def start_cleanup(self, confirm: object) -> dict[str, Any]:
        """在用户确认后启动后台清理并立即返回任务快照。"""
        if confirm != "cleanup":
            raise LibraryCleanupError(400, '确认字段必须是 "cleanup"')
        root = Path(self._current_root())
        with self._job_lock:
            self._ensure_not_running_locked()
            scan = self._scan_ready
            if scan is None:
                raise LibraryCleanupError(409, "请先扫描残留资源")
            if self._scan_root is None or self._scan_root.resolve() != root.resolve():
                self._scan_ready = None
                self._scan_root = None
                raise LibraryCleanupError(409, "库位置已变化，请重新扫描残留资源")
            if not scan.get("hasWork"):
                raise LibraryCleanupError(409, "没有可清理的残留资源")
            manager = self._provider_manager()
            self._freeze_locked(manager)
            self._scan_ready = None
            self._scan_root = None
            self._job = {
                **self._idle_job(),
                "state": "running",
                "kind": "cleanup",
                "startedAt": utc_now(),
                "scan": copy.deepcopy(scan),
                "progress": {
                    "done": 0,
                    "total": len(scan.get("games") or ()) + 1,
                    "game": None,
                    "message": "正在清理残留资源",
                },
            }
            snapshot = copy.deepcopy(self._job)
        try:
            threading.Thread(
                target=self._run_cleanup,
                args=(root, scan),
                name="library-cleanup-run",
                daemon=True,
            ).start()
        except BaseException as exc:
            self._finish_job("failed", error=f"无法启动清理线程: {exc}")
            raise LibraryCleanupError(500, f"无法启动清理线程: {exc}") from exc
        return snapshot

    # --- 内部:任务状态与互斥 -------------------------------------------------

    def _ensure_not_running_locked(self) -> None:
        """有任务运行时拒绝新任务(调用方已持锁)。"""
        if self._job.get("state") == "running":
            raise LibraryCleanupError(409, "已有清理任务在进行")

    def _provider_manager(self) -> Any:
        """调用任务管理器提供回调;没有提供时为 ``None``。"""
        if not callable(self._tasks_provider):
            return None
        try:
            return self._tasks_provider()
        except Exception:
            return None

    def _freeze_locked(self, manager: Any) -> None:
        """在任务队列未被冻结时写入清理冻结原因(调用方已持锁)。"""
        if manager is None:
            self._blocked_tasks = None
            return
        reason = getattr(manager, "blocked_reason", None)
        if reason is not None:
            raise LibraryCleanupError(409, "任务队列已冻结，无法同时运行清理")
        setter = getattr(manager, "set_blocked", None)
        if callable(setter):
            try:
                setter(CLEANUP_BLOCK_REASON)
            except Exception as exc:
                raise LibraryCleanupError(500, f"无法冻结任务队列: {exc}") from exc
        self._blocked_tasks = manager

    def _task_manager(self) -> Any:
        """返回本次任务冻结的任务管理器,否则回退到提供回调。"""
        with self._job_lock:
            manager = self._blocked_tasks
        if manager is not None:
            return manager
        return self._provider_manager()

    def _set_progress(
        self, done: int, total: int, game: str | None, message: str
    ) -> None:
        """更新运行中的任务进度。"""
        with self._job_lock:
            if self._job.get("state") != "running":
                return
            self._job["progress"] = {
                "done": max(0, int(done)),
                "total": max(0, int(total)),
                "game": game,
                "message": message,
            }

    def _finish_job(
        self,
        state: str,
        *,
        error: str | None = None,
        result: Any = _UNSET,
        scan: Any = _UNSET,
        scan_ready: Any = _UNSET,
        scan_root: Path | None = None,
    ) -> None:
        """写入终态并解除本次任务设置的队列冻结。"""
        with self._job_lock:
            job = dict(self._job)
            job["state"] = state
            job["error"] = error
            job["finishedAt"] = utc_now()
            job["progress"] = None
            if result is not _UNSET:
                job["result"] = result
            if scan is not _UNSET:
                job["scan"] = scan
                self._scan_ready = scan_ready if scan_ready is not _UNSET else None
                self._scan_root = scan_root if self._scan_ready is not None else None
            self._job = job
            manager = self._blocked_tasks
            self._blocked_tasks = None
        if (
            manager is not None
            and getattr(manager, "blocked_reason", None) == CLEANUP_BLOCK_REASON
            and callable(getattr(manager, "set_blocked", None))
        ):
            try:
                manager.set_blocked(None)
            except Exception as exc:
                get_logger("host").warning("清理结束后解除任务队列冻结失败: %s", exc)

    # --- 内部:扫描 -----------------------------------------------------------

    def _run_scan(self, root: Path) -> None:
        """后台扫描线程入口。"""
        try:
            document = self._build_scan(root)
        except BaseException as exc:
            message = str(exc).strip() or type(exc).__name__
            self._finish_job("failed", error=message)
            get_logger("host").warning("清理扫描失败: %s", message)
            return
        self._finish_job("done", scan=document, scan_ready=document, scan_root=root)

    @staticmethod
    def _game_identity(root: Path, game: str) -> tuple[str, str | None]:
        """读取清单判断游戏的类别与当前版本,仅用于 busy/error 展示。"""
        try:
            current = read_manifest(root)
        except Exception:
            return "installed", None
        if current is None:
            return "orphan", None
        row = next((item for item in current.games if item.id == game), None)
        if row is None:
            return "orphan", None
        active = row.generation if isinstance(row.generation, str) else None
        return "installed", active

    @staticmethod
    def _base_game_row(
        game: str, kind: str, active: str | None, status: str, reason: str | None
    ) -> dict[str, Any]:
        """构造没有计划计数的游戏行。"""
        return {
            "game": game,
            "kind": kind,
            "active": active,
            "status": status,
            "reason": reason,
            "files": 0,
            "bytes": 0,
            "dirs": 0,
            "hasWork": False,
            "recoverStaging": False,
            "counts": _zero_counts(),
        }

    def _build_scan(self, root: Path) -> dict[str, Any]:
        """执行一次完整扫描并组装就业文档。"""
        manager = self._task_manager()
        games = discover_cleanup_games(root)
        try:
            library_plan: Any = plan_library_cleanup(root)
            library_error: str | None = None
        except CleanupError as exc:
            library_plan = None
            library_error = str(exc)

        rows: list[dict[str, Any]] = []
        total = len(games) + 1
        for index, game in enumerate(games):
            self._set_progress(index, total, game, f"正在扫描 {game}")
            rows.append(self._scan_one_game(root, game, manager))

        active_tasks = _has_active_tasks(manager)
        any_busy_game = any(row["status"] == "busy" for row in rows)
        if library_error is not None:
            library = {
                "status": "error",
                "reason": library_error,
                "files": 0,
                "bytes": 0,
                "dirs": 0,
                "hasWork": False,
            }
        elif active_tasks or any_busy_game:
            reason = (
                "有活动任务，暂不清理库级残留"
                if active_tasks
                else "有游戏正被占用，暂不清理库级残留"
            )
            library = {
                "status": "busy",
                "reason": reason,
                "files": 0,
                "bytes": 0,
                "dirs": 0,
                "hasWork": False,
            }
        else:
            library = {
                "status": "ready",
                "reason": None,
                "files": library_plan.planned_files,
                "bytes": library_plan.freed_bytes,
                "dirs": library_plan.dirs_count,
                "hasWork": library_plan.has_work,
            }
        self._set_progress(len(games), total, None, "正在汇总扫描结果")
        total_files = sum(int(row["files"]) for row in rows) + int(library["files"])
        total_bytes = sum(int(row["bytes"]) for row in rows) + int(library["bytes"])
        total_dirs = sum(int(row["dirs"]) for row in rows) + int(library["dirs"])
        has_work = any(bool(row["hasWork"]) for row in rows) or bool(library["hasWork"])
        return {
            "scannedAt": utc_now(),
            "keepIndex": CLEANUP_KEEP_INDEX,
            "totalFiles": total_files,
            "totalBytes": total_bytes,
            "totalDirs": total_dirs,
            "hasWork": has_work,
            "games": rows,
            "library": library,
        }

    def _scan_one_game(
        self, root: Path, game: str, manager: Any
    ) -> dict[str, Any]:
        """在游戏锁内扫描单个游戏;被占用或出错时返回对应状态行。"""
        kind, active = self._game_identity(root, game)
        if game in _active_task_games(manager):
            return self._base_game_row(game, kind, active, "busy", "有活动任务")
        try:
            with game_collection_lock(root, game):
                if game in _active_task_games(manager):
                    return self._base_game_row(game, kind, active, "busy", "有活动任务")
                try:
                    plan = plan_game_cleanup(root, game)
                except CleanupError as exc:
                    return self._base_game_row(game, kind, active, "error", str(exc))
        except CollectionInProgressError:
            return self._base_game_row(
                game, kind, active, "busy", "游戏正被其他任务占用"
            )
        except (OSError, ValueError) as exc:
            return self._base_game_row(
                game, kind, active, "error", f"无法扫描该游戏: {exc}"
            )
        return {
            "game": game,
            "kind": plan.kind,
            "active": plan.active,
            "status": "ready",
            "reason": None,
            "files": plan.planned_files,
            "bytes": plan.freed_bytes,
            "dirs": plan.dirs_count,
            "hasWork": plan.has_work,
            "recoverStaging": plan.recover_staging,
            "counts": plan.counts,
        }

    # --- 内部:清理 -----------------------------------------------------------

    def _run_cleanup(self, root: Path, scan: dict[str, Any]) -> None:
        """后台清理线程入口。"""
        try:
            result = self._execute_cleanup(root, scan)
        except BaseException as exc:
            message = str(exc).strip() or type(exc).__name__
            self._finish_job("failed", error=message)
            get_logger("host").warning("清理残留资源失败: %s", message)
            return
        self._finish_job("done", result=result)
        get_logger("host").info(
            "残留资源清理完成: 删除 %s 个文件、%s 个目录，释放 %s 字节"
            "（跳过 %s 个游戏，失败 %s 个游戏）",
            result["removedFiles"],
            result["removedDirs"],
            result["freedBytes"],
            result["skippedGames"],
            result["failedGames"],
        )

    @staticmethod
    def _skipped_game_row(game: str, reason: str) -> dict[str, Any]:
        """构造清理跳过行。"""
        return {
            "game": game,
            "status": "skipped",
            "reason": reason,
            "removedFiles": 0,
            "removedDirs": 0,
            "freedBytes": 0,
            "plannedFiles": 0,
            "counts": _zero_counts(),
        }

    @staticmethod
    def _error_game_row(game: str, reason: str) -> dict[str, Any]:
        """构造清理失败行。"""
        return {
            "game": game,
            "status": "error",
            "reason": reason,
            "removedFiles": 0,
            "removedDirs": 0,
            "freedBytes": 0,
            "plannedFiles": 0,
            "counts": _zero_counts(),
        }

    def _forget_stats(self, root: Path, game: str, applied: AppliedCleanup) -> None:
        """清理成功后丢弃该游戏的统计缓存。"""
        if not (applied.removed_files or applied.removed_dirs):
            return
        try:
            stats_module.forget(root, game)
        except Exception as exc:
            get_logger("host").warning("清理后刷新统计缓存失败(%s): %s", game, exc)

    def _cleanup_one_game(
        self, root: Path, game: str, manager: Any
    ) -> tuple[dict[str, Any], bool]:
        """在锁内重新规划并清理单个游戏,返回结果行与是否因占用跳过。"""
        if game in _active_task_games(manager):
            return self._skipped_game_row(game, "有活动任务"), True
        try:
            with game_collection_lock(root, game):
                if game in _active_task_games(manager):
                    return self._skipped_game_row(game, "有活动任务"), True
                try:
                    plan = plan_game_cleanup(root, game)
                except CleanupError as exc:
                    return self._error_game_row(game, str(exc)), False
                if not plan.has_work:
                    return (
                        {
                            "game": game,
                            "status": "done",
                            "reason": None,
                            "removedFiles": 0,
                            "removedDirs": 0,
                            "freedBytes": 0,
                            "plannedFiles": 0,
                            "counts": _zero_counts(),
                        },
                        False,
                    )
                try:
                    applied = apply_game_cleanup(root, plan)
                except CleanupApplyError as exc:
                    applied = AppliedCleanup(
                        exc.removed_files, exc.removed_dirs, exc.freed_bytes
                    )
                    self._forget_stats(root, game, applied)
                    return (
                        {
                            "game": game,
                            "status": "error",
                            "reason": str(exc),
                            "removedFiles": exc.removed_files,
                            "removedDirs": exc.removed_dirs,
                            "freedBytes": exc.freed_bytes,
                            "plannedFiles": plan.planned_files,
                            "counts": plan.counts,
                        },
                        False,
                    )
                self._forget_stats(root, game, applied)
                return (
                    {
                        "game": game,
                        "status": "done",
                        "reason": None,
                        "removedFiles": applied.removed_files,
                        "removedDirs": applied.removed_dirs,
                        "freedBytes": applied.freed_bytes,
                        "plannedFiles": plan.planned_files,
                        "counts": plan.counts,
                    },
                    False,
                )
        except CollectionInProgressError:
            return self._skipped_game_row(game, "游戏正被其他任务占用"), True
        except (OSError, ValueError) as exc:
            return self._error_game_row(game, f"无法清理该游戏: {exc}"), False

    def _cleanup_library(
        self, root: Path, manager: Any, busy_seen: bool
    ) -> dict[str, Any]:
        """清理库根级残留;有活动任务或游戏被占用时跳过。"""
        if busy_seen or _has_active_tasks(manager):
            return {
                "status": "skipped",
                "reason": "有活动任务或游戏正被占用，跳过库级残留清理",
                "removedFiles": 0,
                "removedDirs": 0,
                "freedBytes": 0,
            }
        try:
            plan = plan_library_cleanup(root)
        except CleanupError as exc:
            return {
                "status": "error",
                "reason": str(exc),
                "removedFiles": 0,
                "removedDirs": 0,
                "freedBytes": 0,
            }
        if not plan.has_work:
            return {
                "status": "done",
                "reason": None,
                "removedFiles": 0,
                "removedDirs": 0,
                "freedBytes": 0,
            }
        try:
            applied = apply_library_cleanup(root, plan)
        except CleanupApplyError as exc:
            return {
                "status": "error",
                "reason": str(exc),
                "removedFiles": exc.removed_files,
                "removedDirs": exc.removed_dirs,
                "freedBytes": exc.freed_bytes,
            }
        except (CleanupError, OSError) as exc:
            return {
                "status": "error",
                "reason": str(exc),
                "removedFiles": 0,
                "removedDirs": 0,
                "freedBytes": 0,
            }
        return {
            "status": "done",
            "reason": None,
            "removedFiles": applied.removed_files,
            "removedDirs": applied.removed_dirs,
            "freedBytes": applied.freed_bytes,
        }

    def _execute_cleanup(self, root: Path, scan: dict[str, Any]) -> dict[str, Any]:
        """执行一次完整清理并汇总结果。"""
        manager = self._task_manager()
        game_ids = [
            row.get("game")
            for row in (scan.get("games") or [])
            if isinstance(row, dict) and isinstance(row.get("game"), str)
        ]
        total = len(game_ids) + 1
        result: dict[str, Any] = {
            "keepIndex": CLEANUP_KEEP_INDEX,
            "removedFiles": 0,
            "removedDirs": 0,
            "freedBytes": 0,
            "failedGames": 0,
            "skippedGames": 0,
            "games": [],
            "library": {
                "status": "skipped",
                "reason": None,
                "removedFiles": 0,
                "removedDirs": 0,
                "freedBytes": 0,
            },
        }
        busy_seen = False
        for index, game in enumerate(game_ids):
            self._set_progress(index, total, game, f"正在清理 {game}")
            row, skipped_busy = self._cleanup_one_game(root, game, manager)
            busy_seen = busy_seen or skipped_busy
            result["games"].append(row)
            result["removedFiles"] += int(row["removedFiles"])
            result["removedDirs"] += int(row["removedDirs"])
            result["freedBytes"] += int(row["freedBytes"])
            if row["status"] == "error":
                result["failedGames"] += 1
            elif row["status"] == "skipped":
                result["skippedGames"] += 1
        self._set_progress(len(game_ids), total, None, "正在清理库级残留")
        library = self._cleanup_library(root, manager, busy_seen)
        result["library"] = library
        result["removedFiles"] += int(library["removedFiles"])
        result["removedDirs"] += int(library["removedDirs"])
        result["freedBytes"] += int(library["freedBytes"])
        if result["removedFiles"] or result["removedDirs"]:
            self._notify_changed()
        self._set_progress(total, total, None, "清理完成")
        return result

    def _notify_changed(self) -> None:
        """通知外层库占用缓存失效。"""
        callback = self._on_library_changed
        if not callable(callback):
            return
        try:
            callback()
        except Exception as exc:
            get_logger("host").warning("清理后刷新库占用缓存失败: %s", exc)


__all__ = [
    "CLEANUP_BLOCK_REASON",
    "LibraryCleanupError",
    "LibraryCleanupService",
]
