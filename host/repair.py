"""存储、资源库与已安装插件的安全诊断和修复。"""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import stat
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from core.paths import default_library_hint, writable_root
from core.plugins import PLUGIN_META_NAME, PluginError, load_manifest
from host.first_run import STAGING_NAME, FirstRunError, default_storage_root, ensure_layout

LAYOUT_DIRS = {
    "data": "data",
    "plugins": "plugins",
    "updates": "updates",
    "libraryRoot": "library-root",
}
_BROKEN_SUFFIX = re.compile(r"\.broken-\d{8}-\d{6}-\d{6}$")
_REPARSE_POINT_ATTRIBUTE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_REPAIR_BLOCK_REASON = "安全修复进行中"
_RESTART_BLOCK_REASON = "安全修复已完成，请重启程序"


class RepairError(RuntimeError):
    """安全修复失败，保留已完成动作以供 API 返回。"""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        actions: list[str] | None = None,
        restart_required: bool = False,
    ) -> None:
        """保存 HTTP 状态、失败原因和已完成的修复动作。"""
        super().__init__(message)
        self.status = int(status)
        self.actions = list(actions or ())
        self.restart_required = bool(restart_required)

    def to_document(self) -> dict[str, Any]:
        """生成修复失败的 JSON 文档。"""
        return {
            "ok": False,
            "actions": list(self.actions),
            "problems": [str(self)],
            "restartRequired": self.restart_required,
        }


def _lexists(path: Path) -> bool:
    """检查目录项是否存在，包括断开的符号链接。"""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _is_reparse_point(path: Path) -> bool:
    """判断路径是否为符号链接或 Windows reparse point；读取失败时拒绝跟随。"""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(_REPARSE_POINT_ATTRIBUTE and attributes & _REPARSE_POINT_ATTRIBUTE)


def _path_state(path: Path) -> tuple[bool, bool, bool]:
    """返回路径项是否存在、是否为目录、是否为 reparse point。"""
    exists = _lexists(path)
    return exists, path.is_dir() if exists else False, _is_reparse_point(path)


def _same_path(left: str | Path | None, right: str | Path) -> bool:
    """按平台路径规则比较两个路径字符串。"""
    if left is None:
        return False
    try:
        first = os.path.normcase(os.path.abspath(os.path.expanduser(str(left))))
        second = os.path.normcase(os.path.abspath(os.path.expanduser(str(right))))
    except (OSError, TypeError, ValueError):
        return False
    return first == second


class RepairService:
    """诊断并修复存储布局及损坏的已安装插件目录。

    Args:
        get_settings: 返回当前 ``Settings`` 快照。
        save_settings: 原子保存 ``Settings`` 快照。
        plugins_root: 返回与 ``PluginManager.installed_root`` 一致的路径。
        plugin_refresh: 刷新插件注册表及其请求侧白名单。
        tasks_provider: 返回当前任务管理器或 ``None``。
        library_root_provider: 返回启动时实际使用的库根；缺省时用设置或默认库根。
    """

    def __init__(
        self,
        *,
        get_settings: Callable[[], Any],
        save_settings: Callable[[Any], None],
        plugins_root: Callable[[], str | Path | None],
        plugin_refresh: Callable[[], None],
        tasks_provider: Callable[[], Any] | None,
        library_root_provider: Callable[[], str | Path | None] | None = None,
    ) -> None:
        """保存依赖回调并创建单次修复锁。"""
        self._get_settings = get_settings
        self._save_settings = save_settings
        self._plugins_root = plugins_root
        self._plugin_refresh = plugin_refresh
        self._tasks_provider = tasks_provider
        self._library_root_provider = library_root_provider
        self._run_lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        """只读诊断当前存储根、库根、布局、插件和迁移暂存目录。"""
        try:
            settings = self._get_settings()
            storage = self._storage_path(settings)
            library = self._library_path(settings, storage)
        except Exception as exc:
            raise RepairError(500, f"无法读取当前存储设置：{exc}") from exc

        problems: list[str] = []
        storage_exists = False
        storage_is_dir = False
        storage_reparse = False
        storage_writable = False
        if storage is None:
            problems.append("无法确定存储根目录")
        else:
            storage_exists, storage_is_dir, storage_reparse = _path_state(storage)
            storage_writable = bool(
                storage_exists
                and storage_is_dir
                and not storage_reparse
                and os.access(storage, os.W_OK | os.X_OK)
            )
            if not storage_exists:
                problems.append(f"存储根不存在：{storage}")
            elif not storage_is_dir:
                problems.append(f"存储根不是目录：{storage}")
            if storage_reparse:
                problems.append("存储根是符号链接或 reparse point")
            if storage_is_dir and not storage_writable:
                problems.append("存储根不可写")

        layout = {
            name: bool(
                storage is not None
                and (storage / directory).is_dir()
                and not _is_reparse_point(storage / directory)
            )
            for name, directory in LAYOUT_DIRS.items()
        }
        for name, present in layout.items():
            if not present:
                problems.append(
                    f"存储目录缺失或不可用：{LAYOUT_DIRS[name]}"
                )

        library_exists = False
        library_is_library = False
        if library is None:
            problems.append("无法确定资源库目录")
        else:
            library_exists, library_is_dir, _ = _path_state(library)
            if not library_exists:
                problems.append(f"资源库目录不存在：{library}")
            elif not library_is_dir:
                problems.append(f"资源库路径不是目录：{library}")
            else:
                library_is_library = any(
                    (library / marker).is_file()
                    for marker in ("manifest.json", "library.json")
                )
                if not library_is_library:
                    problems.append("库目录里没有资源清单（manifest.json 或 library.json）")

        plugins = self._diagnose_plugins(problems)
        if storage is not None and _lexists(storage / STAGING_NAME):
            problems.append("发现未完成迁移的暂存目录 .liovault-migrating")

        return {
            "storageRoot": str(storage) if storage is not None else None,
            "storageExists": storage_exists,
            "storageWritable": storage_writable,
            "libraryRoot": str(library) if library is not None else None,
            "libraryExists": library_exists,
            "libraryIsLibrary": library_is_library,
            "layout": layout,
            "plugins": plugins,
            "problems": problems,
        }

    def run(self, confirm: object) -> dict[str, Any]:
        """冻结任务队列并按固定顺序修复；成功时返回最终诊断。"""
        if confirm != "repair":
            raise RepairError(400, '确认字段必须是 "repair"')
        if not self._run_lock.acquire(blocking=False):
            raise RepairError(409, "已有安全修复正在进行")

        actions: list[str] = []
        manager = None
        frozen = False
        keep_frozen = False
        restart_required = False
        failure: RepairError | None = None
        try:
            if self._tasks_provider is not None:
                manager = self._tasks_provider()
            if manager is not None:
                if getattr(manager, "blocked_reason", None) is not None:
                    raise RepairError(409, "任务队列已冻结，无法并行运行安全修复")
                manager.set_blocked(_REPAIR_BLOCK_REASON)
                frozen = True
                if self._has_active_tasks(manager):
                    raise RepairError(409, "有活动任务，完成或取消后再运行安全修复")

            initial = self.status()
            settings = self._get_settings()
            original_settings = settings
            pointer_actions: list[str] = []
            storage = Path(initial["storageRoot"]) if initial["storageRoot"] else None
            storage_exists, storage_is_dir, storage_reparse = (
                _path_state(storage) if storage is not None else (False, False, False)
            )
            storage_invalid = (
                storage is None
                or not storage_exists
                or not storage_is_dir
                or storage_reparse
            )
            new_storage = storage
            if storage_invalid:
                try:
                    new_storage = ensure_layout(default_storage_root())
                except (FirstRunError, OSError, ValueError) as exc:
                    raise RepairError(500, f"无法重置存储根：{exc}") from exc
                if storage is None or not _same_path(storage, new_storage):
                    settings = dataclasses.replace(settings, storage_root=str(new_storage))
                    pointer_actions.append(f"已将存储根设置为 {new_storage}")

            current_library = Path(initial["libraryRoot"]) if initial["libraryRoot"] else None
            library_exists, library_is_dir, _ = (
                _path_state(current_library)
                if current_library is not None
                else (False, False, False)
            )
            library_changed = current_library is None or not library_exists or not library_is_dir
            if library_changed:
                if new_storage is None:
                    raise RepairError(500, "无法确定修复后的资源库目录")
                new_library = new_storage / "library-root"
                if _is_reparse_point(new_library):
                    raise RepairError(500, "默认资源库目录是符号链接或 reparse point")
                if new_library.exists() and not new_library.is_dir():
                    raise RepairError(500, "默认资源库路径不是目录")
                has_marker = any(
                    (new_library / marker).is_file()
                    for marker in ("manifest.json", "library.json")
                )
                try:
                    new_library.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise RepairError(500, f"无法创建默认资源库目录：{exc}") from exc
                if current_library is None or not _same_path(current_library, new_library):
                    settings = dataclasses.replace(settings, library_root=str(new_library))
                    pointer_actions.append(f"已将资源库位置设置为 {new_library}")
                if has_marker:
                    actions.append("已将资源库位置指向新存储根中现有的资源库")
                else:
                    actions.append("已创建默认资源库目录；原资源库未改动")
                current_library = new_library

            try:
                before_layout = {
                    name: (new_storage / directory).is_dir()
                    and not _is_reparse_point(new_storage / directory)
                    for name, directory in LAYOUT_DIRS.items()
                }
                ensure_layout(new_storage)
            except (FirstRunError, OSError, ValueError) as exc:
                raise RepairError(500, f"无法补齐存储目录布局：{exc}") from exc
            missing_layout = [
                LAYOUT_DIRS[name]
                for name, present in before_layout.items()
                if not present
            ]
            if missing_layout:
                actions.append("已补齐存储目录布局：" + "、".join(missing_layout))
            else:
                actions.append("已确认存储目录布局完整")

            staging = new_storage / STAGING_NAME
            if _lexists(staging):
                try:
                    if _is_reparse_point(staging):
                        if staging.is_dir():
                            raise OSError("暂存路径是 reparse point，拒绝递归删除")
                        staging.unlink()
                    elif staging.is_dir():
                        shutil.rmtree(staging)
                    else:
                        staging.unlink()
                except OSError as exc:
                    raise RepairError(500, f"无法清理迁移暂存目录：{exc}") from exc
                actions.append("已清理迁移暂存目录 .liovault-migrating")

            initial_plugins = [item for item in initial["plugins"] if not item["ok"]]
            for plugin in initial_plugins:
                plugin_path = Path(plugin["path"])
                plugins_root = self._plugin_root_path()
                if plugins_root is None or not _same_path(plugin_path.parent, plugins_root):
                    raise RepairError(500, f"插件目录位置已变化，拒绝隔离：{plugin['id']}")
                if not _lexists(plugin_path):
                    continue
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
                destination = plugin_path.with_name(f"{plugin_path.name}.broken-{stamp}")
                if _lexists(destination):
                    raise RepairError(500, f"隔离目标已存在：{destination}")
                try:
                    plugin_path.rename(destination)
                except OSError as exc:
                    raise RepairError(
                        500, f"无法隔离损坏插件 {plugin['id']}：{exc}"
                    ) from exc
                actions.append(
                    f"已隔离损坏插件 {plugin['id']}（内容保留）；可从插件页重新安装"
                )

            try:
                self._plugin_refresh()
            except Exception as exc:
                raise RepairError(500, f"刷新插件列表失败：{exc}") from exc
            actions.append("已刷新插件列表")

            pointers_changed = (
                settings.storage_root != original_settings.storage_root
                or settings.library_root != original_settings.library_root
            )
            if pointers_changed:
                try:
                    self._save_settings(settings)
                except Exception as exc:
                    raise RepairError(500, f"保存修复后的存储设置失败：{exc}") from exc
                restart_required = True
                keep_frozen = True
                actions.extend(f"{action}，重启后生效" for action in pointer_actions)
                if manager is not None:
                    manager.set_blocked(_RESTART_BLOCK_REASON)

            result = self.status()
        except RepairError as exc:
            failure = RepairError(
                exc.status,
                str(exc),
                actions=actions + exc.actions,
                restart_required=restart_required or exc.restart_required,
            )
        except Exception as exc:
            failure = RepairError(
                500,
                f"安全修复失败：{exc}",
                actions=actions,
                restart_required=restart_required,
            )
        finally:
            if frozen and keep_frozen:
                try:
                    if manager.blocked_reason != _RESTART_BLOCK_REASON:
                        manager.set_blocked(_RESTART_BLOCK_REASON)
                except Exception as exc:
                    if failure is None:
                        failure = RepairError(
                            500,
                            f"修复设置已保存，但无法保持任务队列冻结：{exc}",
                            actions=actions,
                            restart_required=True,
                        )
            elif frozen:
                try:
                    if manager.blocked_reason == _REPAIR_BLOCK_REASON:
                        manager.set_blocked(None)
                except Exception as exc:
                    if failure is None:
                        failure = RepairError(
                            500,
                            f"安全修复结束后无法解冻任务队列：{exc}",
                            actions=actions,
                            restart_required=restart_required,
                        )
                    else:
                        failure = RepairError(
                            failure.status,
                            f"{failure}；另外无法解冻任务队列：{exc}",
                            actions=failure.actions,
                            restart_required=failure.restart_required,
                        )
            self._run_lock.release()

        if failure is not None:
            raise failure
        return {
            "ok": True,
            "actions": actions,
            "problems": result["problems"],
            "restartRequired": restart_required,
        }

    def _storage_path(self, settings: Any) -> Path | None:
        """按设置优先级解析有效存储根。"""
        configured = getattr(settings, "storage_root", "")
        if isinstance(configured, str) and configured.strip():
            return Path(configured).expanduser()
        return Path(writable_root()).expanduser()

    def _library_path(self, settings: Any, storage: Path | None) -> Path | None:
        """解析设置库根、当前 host 库根或平台默认库根。"""
        configured = getattr(settings, "library_root", "")
        if isinstance(configured, str) and configured.strip():
            return Path(configured).expanduser()
        if self._library_root_provider is not None:
            current = self._library_root_provider()
            if current is not None:
                return Path(current).expanduser()
        return default_library_hint()

    def _plugin_root_path(self) -> Path | None:
        """返回注入的安装插件根路径。"""
        root = self._plugins_root()
        return Path(root) if root is not None else None

    def _diagnose_plugins(self, all_problems: list[str]) -> list[dict[str, Any]]:
        """只检查安装插件根下的直接子目录，不扫描开发插件仓。"""
        try:
            root = self._plugin_root_path()
        except Exception as exc:
            all_problems.append(f"无法确定已安装插件目录：{exc}")
            return []
        if root is None or not root.is_dir() or _is_reparse_point(root):
            return []

        result: list[dict[str, Any]] = []
        try:
            with os.scandir(root) as entries:
                children = sorted(entries, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            all_problems.append(f"无法读取已安装插件目录：{exc}")
            return []

        for entry in children:
            path = Path(entry.path)
            is_reparse = _is_reparse_point(path)
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError:
                is_directory = False
            if not is_directory and not is_reparse:
                continue
            if _BROKEN_SUFFIX.search(entry.name):
                continue
            plugin_problems = self._plugin_problems(path, is_reparse=is_reparse)
            result.append(
                {
                    "id": entry.name,
                    "path": str(path),
                    "ok": not plugin_problems,
                    "problems": plugin_problems,
                }
            )
            all_problems.extend(
                f"插件 {entry.name}：{problem}" for problem in plugin_problems
            )
        return result

    @staticmethod
    def _plugin_problems(path: Path, *, is_reparse: bool) -> list[str]:
        """检查已安装插件清单、游戏元数据文件和 viewer 目录。"""
        if is_reparse:
            return ["插件目录是符号链接或 reparse point"]
        manifest_path = path / PLUGIN_META_NAME
        if not manifest_path.is_file():
            return ["缺少 plugin.json"]
        try:
            manifest = load_manifest(manifest_path, expected_id=path.name)
        except (OSError, ValueError, PluginError) as exc:
            return [f"plugin.json 不可解析：{exc}"]

        problems: list[str] = []
        game_path = path.joinpath(*PurePosixPath(manifest.game).parts)
        if not game_path.is_file():
            problems.append(f"清单指向的游戏文件缺失：{manifest.game}")
        viewer_relative = manifest.viewer or "viewer"
        viewer_path = path.joinpath(*PurePosixPath(viewer_relative).parts)
        if not viewer_path.is_dir():
            problems.append(f"viewer 目录缺失：{viewer_relative}")
        return problems

    @staticmethod
    def _has_active_tasks(manager: Any) -> bool:
        """检查冻结后的队列是否仍有 pending 或 running 任务。"""
        checker = getattr(manager, "has_active_tasks", None)
        if callable(checker):
            return bool(checker())
        return any(
            getattr(record, "state", None) in ("pending", "running")
            or getattr(getattr(record, "state", None), "value", None)
            in ("pending", "running")
            for record in manager.list()
        )
