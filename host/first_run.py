"""首次启动存储位置向导与旧布局迁移。

本模块只负责选择存储根、识别旧布局和复制旧数据。它不负责启动服务、不删除
旧数据，也不参与源码态或带控制台启动；命令行入口决定什么时候以交互模式调用
这里的向导。
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from core.paths import default_library_hint, set_storage_root, storage_root, writable_root
from host.settings import Settings, save_settings

STORAGE_DIRS = ("library-root", "data", "plugins", "updates")
STAGING_NAME = ".liovault-migrating"
HEADROOM_BYTES = 512 * 1024 * 1024

ProgressCallback = Callable[[int, int, int, int], None]


class FirstRunError(RuntimeError):
    """首次启动存储位置或旧数据迁移失败。"""


@dataclass(frozen=True)
class LegacyData:
    """已发现的旧库和旧可写数据目录。

    Attributes:
        library: 旧库根目录；没有非空旧库时为 ``None``。
        data_root: 旧可写数据根目录。
        sources: ``(目标目录名, 源目录)`` 元组，只包含非空的 data/plugins/updates。
    """

    library: Path | None
    data_root: Path
    sources: tuple[tuple[str, Path], ...]

    @property
    def has_data(self) -> bool:
        """返回是否发现任意旧库或旧可写数据。"""
        return self.library is not None or bool(self.sources)


class _SettingsSaveError(FirstRunError):
    """保存新设置失败，但本进程已经可以使用新存储根。"""

    def __init__(self, settings: Settings, cause: BaseException) -> None:
        """保存待使用的设置和原始异常。

        Args:
            settings: 已激活存储根的新设置。
            cause: 保存设置时捕获的原始异常。
        """
        self.settings = settings
        self.cause = cause
        super().__init__(f"设置保存失败: {cause}")


def _normal_path(path: str | os.PathLike[str]) -> str:
    """返回用于路径比较的规范化路径。"""
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def _is_within(root: str, candidate: str) -> bool:
    """判断规范化路径是否相同或位于另一路径内。"""
    try:
        return os.path.commonpath((root, candidate)) == root
    except ValueError:
        return False


def _is_reparse_point(path: Path) -> bool:
    """判断路径是否为符号链接或 Windows reparse point。

    Args:
        path: 待检查路径。

    Returns:
        bool: 路径为链接/reparse point 时返回 ``True``，不存在时返回 ``False``。
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    attribute = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attribute & reparse)


def _has_entries(path: Path) -> bool:
    """判断目录是否至少包含一个条目。"""
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is not None
    except OSError as exc:
        raise FirstRunError(f"无法读取目录 {path}: {exc}") from exc


def _absolute_path(path: str | os.PathLike[str], label: str) -> Path:
    """展开并校验绝对路径。"""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise FirstRunError(f"{label}必须是绝对路径: {path}")
    return candidate


def _fixed_drive(letter: str) -> bool:
    """判断 Windows 盘符是否为存在的固定盘。"""
    drive = Path(f"{letter}:\\")
    if not drive.is_dir():
        return False
    try:
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(str(drive))
    except (AttributeError, OSError):
        # 非 Windows 测试环境可能没有 windll；目录存在时退化为可用盘判断。
        return True
    return int(drive_type) == 3  # DRIVE_FIXED


def default_storage_root() -> Path:
    """返回首次启动建议的存储根，不创建目录。

    Windows 从 ``D:`` 到 ``Z:`` 选择第一个存在的固定盘并返回 ``<盘>\\LioVault``；
    没有其它固定盘时使用用户主目录。其它平台直接使用用户主目录。

    Returns:
        Path: 绝对存储根建议路径。
    """
    if os.name == "nt":
        for code in range(ord("D"), ord("Z") + 1):
            letter = chr(code)
            if _fixed_drive(letter):
                return Path(f"{letter}:\\LioVault")
    return Path.home() / "LioVault"


def discover_legacy(settings: Settings) -> LegacyData:
    """发现旧库和旧可写数据，不创建目录。

    Args:
        settings: 当前设置快照。

    Returns:
        LegacyData: 发现到的非空旧目录。

    Raises:
        FirstRunError: 目录存在但无法读取。
    """
    data_root = writable_root()
    configured = settings.library_root.strip()
    if configured:
        candidate = Path(configured).expanduser()
        library_hint = candidate if candidate.is_absolute() else default_library_hint()
    else:
        library_hint = default_library_hint()

    library: Path | None = None
    if library_hint.is_dir() and _has_entries(library_hint):
        library = library_hint

    sources: list[tuple[str, Path]] = []
    for name in ("data", "plugins", "updates"):
        source = data_root / name
        if source.is_dir() and _has_entries(source):
            sources.append((name, source))
    return LegacyData(library=library, data_root=data_root, sources=tuple(sources))


def ensure_layout(root: str | Path) -> Path:
    """创建存储根及其四个固定子目录。

    Args:
        root: 存储根路径。

    Returns:
        Path: 展开后的绝对存储根。

    Raises:
        FirstRunError: 路径不是绝对路径、根是文件或目录创建失败。
    """
    destination = _absolute_path(root, "存储根")
    try:
        if _is_reparse_point(destination):
            raise FirstRunError(f"存储根不能是符号链接或 reparse point: {destination}")
        if destination.exists() and not destination.is_dir():
            raise FirstRunError(f"存储根不是目录: {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        for name in STORAGE_DIRS:
            child = destination / name
            if _is_reparse_point(child):
                raise FirstRunError(
                    f"存储目录不能是符号链接或 reparse point: {child}"
                )
            if child.exists() and not child.is_dir():
                raise FirstRunError(f"存储目录不是目录: {child}")
            child.mkdir(parents=True, exist_ok=True)
    except FirstRunError:
        raise
    except OSError as exc:
        raise FirstRunError(f"无法创建存储目录 {destination}: {exc}") from exc
    return destination


def _scan_tree(root: Path) -> tuple[dict[Path, int], tuple[Path, ...]]:
    """扫描普通文件和目录，遇到链接/reparse point 立即失败。"""
    if _is_reparse_point(root):
        raise FirstRunError(f"目录不能是符号链接或 reparse point: {root}")
    if not root.is_dir():
        raise FirstRunError(f"迁移源不是目录: {root}")

    files: dict[Path, int] = {}
    directories: list[Path] = []
    pending: list[tuple[Path, Path]] = [(root, Path())]
    while pending:
        directory, relative = pending.pop()
        if _is_reparse_point(directory):
            raise FirstRunError(f"迁移源包含符号链接或 reparse point: {directory}")
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            raise FirstRunError(f"无法读取迁移源 {directory}: {exc}") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            child = relative / entry.name
            if _is_reparse_point(entry_path):
                raise FirstRunError(
                    f"迁移源包含符号链接或 reparse point: {entry_path}"
                )
            try:
                if entry.is_dir(follow_symlinks=False):
                    directories.append(child)
                    pending.append((entry_path, child))
                elif entry.is_file(follow_symlinks=False):
                    files[child] = int(entry.stat(follow_symlinks=False).st_size)
                else:
                    raise FirstRunError(f"迁移源包含不支持的条目: {entry_path}")
            except FirstRunError:
                raise
            except OSError as exc:
                raise FirstRunError(f"无法读取迁移源条目 {entry_path}: {exc}") from exc
    return files, tuple(directories)


def _remove_tree(path: Path) -> None:
    """删除暂存目录或文件，不跟随链接。"""
    if not os.path.lexists(path):
        return
    if _is_reparse_point(path):
        raise FirstRunError(f"暂存路径不能是符号链接或 reparse point: {path}")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


@dataclass(frozen=True)
class _MigrationPlan:
    """一个旧目录到目标子目录的复制计划。"""

    name: str
    source: Path
    files: dict[Path, int]
    directories: tuple[Path, ...]
    empty_target: bool


def _migration_plans(legacy: LegacyData, destination: Path) -> list[_MigrationPlan]:
    """校验源/目标关系并生成复制计划。"""
    pairs: list[tuple[str, Path]] = []
    if legacy.library is not None:
        pairs.append(("library-root", legacy.library))
    pairs.extend(legacy.sources)

    destination_norm = _normal_path(destination)
    plans: list[_MigrationPlan] = []
    for name, source in pairs:
        source = Path(source).expanduser()
        if _is_reparse_point(source):
            raise FirstRunError(f"迁移源不能是符号链接或 reparse point: {source}")
        if not source.is_dir():
            raise FirstRunError(f"迁移源不是目录: {source}")
        target = destination / name
        source_norm = _normal_path(source)
        target_norm = _normal_path(target)
        if source_norm == target_norm:
            # 目标本来就是源目录时无需复制，也不能把它当作冲突处理。
            continue
        if _is_within(destination_norm, source_norm) or _is_within(source_norm, destination_norm):
            raise FirstRunError(f"迁移目标不能与源目录互相包含: {source} <-> {destination}")

        empty_target = False
        if os.path.lexists(target):
            if _is_reparse_point(target):
                raise FirstRunError(f"迁移目标不能是符号链接或 reparse point: {target}")
            if not target.is_dir():
                raise FirstRunError(f"迁移目标不是目录: {target}")
            if _has_entries(target):
                raise FirstRunError(f"迁移目标目录必须为空: {target}")
            empty_target = True
        files, directories = _scan_tree(source)
        plans.append(_MigrationPlan(name, source, files, directories, empty_target))
    return plans


def _validate_source_relationships(legacy: LegacyData, destination: Path) -> None:
    """在清理暂存目录前拒绝源/目标相互包含，允许源恰好等于其最终子目录。"""
    pairs: list[tuple[str, Path]] = []
    if legacy.library is not None:
        pairs.append(("library-root", legacy.library))
    pairs.extend(legacy.sources)

    destination_norm = _normal_path(destination)
    for name, source in pairs:
        source = Path(source).expanduser()
        if _is_reparse_point(source) or not source.is_dir():
            raise FirstRunError(f"迁移源不是普通目录: {source}")
        source_norm = _normal_path(source)
        if source_norm == _normal_path(destination / name):
            continue
        if _is_within(destination_norm, source_norm) or _is_within(source_norm, destination_norm):
            raise FirstRunError(f"迁移目标不能与源目录互相包含: {source} <-> {destination}")


def _copy_plan(
    plan: _MigrationPlan,
    staging: Path,
    *,
    copied_bytes: int,
    copied_files: int,
    total_bytes: int,
    total_files: int,
    progress: ProgressCallback | None,
) -> tuple[int, int]:
    """复制一个计划并按节流频率报告进度。"""
    target = staging / plan.name
    target.mkdir(parents=True, exist_ok=True)
    for relative in sorted(plan.directories, key=lambda item: (len(item.parts), item.parts)):
        (target / relative).mkdir(parents=True, exist_ok=True)

    if progress is not None and copied_files == 0 and copied_bytes == 0:
        progress(copied_bytes, total_bytes, copied_files, total_files)
    for relative, expected_size in plan.files.items():
        source_file = plan.source / relative
        target_file = target / relative
        source_directory = plan.source
        for part in relative.parts[:-1]:
            source_directory = source_directory / part
            if _is_reparse_point(source_directory) or not source_directory.is_dir():
                raise FirstRunError(
                    f"复制时发现源目录变为链接或不可用: {source_directory}"
                )
        if _is_reparse_point(source_file):
            raise FirstRunError(
                f"复制时发现源文件是符号链接或 reparse point: {source_file}"
            )
        target_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target_file, follow_symlinks=False)
        copied_bytes += expected_size
        copied_files += 1
        if progress is not None and (
            copied_files % 16 == 0 or copied_files == total_files
        ):
            progress(copied_bytes, total_bytes, copied_files, total_files)
    return copied_bytes, copied_files


def migrate_legacy(
    legacy: LegacyData,
    destination: str | Path,
    progress: ProgressCallback | None = None,
) -> None:
    """把旧库和旧可写数据复制到新存储根并原子提交各子目录。

    Args:
        legacy: :func:`discover_legacy` 返回的旧目录快照。
        destination: 新存储根，必须是绝对路径。
        progress: 可选进度回调，参数依次为已复制字节、总字节、已复制文件数、
            总文件数。

    Returns:
        None: 所有目标复制并校验成功后返回。

    Raises:
        FirstRunError: 目标冲突、源目录包含链接、空间不足或迁移校验失败。
        OSError: 复制或提交阶段的底层文件操作失败。
    """
    destination = _absolute_path(destination, "迁移目标")
    if _is_reparse_point(destination):
        raise FirstRunError(f"迁移目标不能是符号链接或 reparse point: {destination}")
    if destination.exists() and not destination.is_dir():
        raise FirstRunError(f"迁移目标不是目录: {destination}")
    _validate_source_relationships(legacy, destination)
    staging = destination / STAGING_NAME
    _remove_tree(staging)
    committed: list[_MigrationPlan] = []
    try:
        plans = _migration_plans(legacy, destination)
        if not plans:
            return

        total_bytes = sum(size for plan in plans for size in plan.files.values())
        total_files = sum(len(plan.files) for plan in plans)
        probe = destination
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        available = int(shutil.disk_usage(probe).free)
        required = total_bytes + HEADROOM_BYTES
        if available < required:
            raise FirstRunError(
                f"迁移需要至少 {required} 字节可用空间,当前只有 {available} 字节"
            )

        destination.mkdir(parents=True, exist_ok=True)
        staging.mkdir(parents=True, exist_ok=True)
        copied_bytes = 0
        copied_files = 0
        for plan in plans:
            copied_bytes, copied_files = _copy_plan(
                plan,
                staging,
                copied_bytes=copied_bytes,
                copied_files=copied_files,
                total_bytes=total_bytes,
                total_files=total_files,
                progress=progress,
            )

        for plan in plans:
            copied_files_map, _copied_dirs = _scan_tree(staging / plan.name)
            expected_files = plan.files
            if (
                len(copied_files_map) != len(expected_files)
                or sum(copied_files_map.values()) != sum(expected_files.values())
                or copied_files_map != expected_files
            ):
                raise FirstRunError(
                    f"迁移校验失败: {plan.source} 的文件数、大小或路径不一致"
                )

        for plan in plans:
            target = destination / plan.name
            if plan.empty_target:
                target.rmdir()
            try:
                os.replace(staging / plan.name, target)
            except BaseException:
                if plan.empty_target and not os.path.lexists(target):
                    target.mkdir(parents=True, exist_ok=True)
                raise
            committed.append(plan)
        _remove_tree(staging)
        if progress is not None:
            progress(copied_bytes, total_bytes, copied_files, total_files)
    except BaseException:
        # 目标只允许预先存在的空目录，因此已提交的目标可以安全回滚为空目录。
        for plan in reversed(committed):
            target = destination / plan.name
            with contextlib.suppress(Exception):
                _remove_tree(target)
                if plan.empty_target:
                    target.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(Exception):
            _remove_tree(staging)
        raise


def _activate_storage(
    settings: Settings,
    legacy: LegacyData,
    mode: str,
    root: Path,
    *,
    ui: Any,
    pin_library: bool,
) -> Settings:
    """完成交互选择后的迁移/新建、进程激活和设置保存。"""
    if mode == "migrate":
        progress = getattr(ui, "migration_progress", None)
        try:
            migrate_legacy(legacy, root, progress=progress if callable(progress) else None)
        finally:
            finish = getattr(ui, "finish_migration", None)
            if callable(finish):
                finish()
    ensure_layout(root)
    prepared = replace(
        settings,
        storage_root=str(root),
        library_root=str(root / "library-root") if pin_library else settings.library_root,
    )
    try:
        save_settings(prepared)
    except Exception as exc:
        set_storage_root(root)
        raise _SettingsSaveError(prepared, exc) from exc
    set_storage_root(root)
    return prepared


def _report_ui_error(ui: Any, error: BaseException) -> None:
    """尽力把异常显示给用户，避免 UI 自身异常覆盖原错误。"""
    reporter = getattr(ui, "error", None)
    if callable(reporter):
        with contextlib.suppress(Exception):
            reporter(str(error) or type(error).__name__)


def prepare_storage(
    settings: Settings,
    *,
    storage: str | Path | None = None,
    interactive: bool = False,
    ui: Any = None,
    pin_library: bool = True,
) -> Settings | None:
    """准备存储根，必要时显示首次启动向导。

    Args:
        settings: 当前设置快照。
        storage: 显式存储根；提供时不进入交互流程。
        interactive: 是否允许显示首次启动向导。
        ui: 可注入的向导 UI；缺省使用 :class:`TkFirstRunUI`。
        pin_library: 是否把库根固定到新存储根下的 ``library-root``。

    Returns:
        Settings | None: 新设置；用户取消时返回 ``None``。

    Raises:
        FirstRunError: 显式路径或非交互激活失败。
    """
    if storage is not None:
        root = ensure_layout(storage)
        prepared = replace(
            settings,
            storage_root=str(root),
            library_root=str(root / "library-root") if pin_library else settings.library_root,
        )
        save_settings(prepared)
        set_storage_root(root)
        return prepared

    if settings.storage_root:
        set_storage_root(settings.storage_root)
        return settings
    if storage_root() is not None:
        return settings
    if not interactive:
        return settings

    owned_ui = ui is None
    if owned_ui:
        try:
            ui = TkFirstRunUI()
        except Exception:
            # 没有图形环境时保持旧启动行为，不让源码态/CI 被 Tk 阻断。
            return settings

    try:
        legacy = discover_legacy(settings)
        try:
            choice = ui.choose(legacy)
        except Exception as exc:
            _report_ui_error(ui, exc)
            return settings
        if choice is None:
            return None
        if not isinstance(choice, tuple) or len(choice) != 2:
            raise FirstRunError("存储位置向导返回了无效选择")
        mode, selected = choice
        if mode == "keep":
            root = _absolute_path(legacy.data_root, "旧数据根")
            library_root = str(legacy.library) if legacy.library is not None else settings.library_root
            prepared = replace(settings, storage_root=str(root), library_root=library_root)
            try:
                save_settings(prepared)
            except Exception as exc:
                _report_ui_error(ui, exc)
            set_storage_root(root)
            return prepared
        if mode not in ("migrate", "fresh") or selected is None:
            raise FirstRunError("存储位置向导返回了无效选择")
        root = _absolute_path(selected, "存储根")
        try:
            return _activate_storage(
                settings,
                legacy,
                mode,
                root,
                ui=ui,
                pin_library=pin_library,
            )
        except _SettingsSaveError as exc:
            _report_ui_error(ui, exc)
            return exc.settings
        except Exception as exc:
            _report_ui_error(ui, exc)
            return settings
    except Exception as exc:
        _report_ui_error(ui, exc)
        return settings
    finally:
        if owned_ui:
            close = getattr(ui, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()


class TkFirstRunUI:
    """Tk 图形向导 UI；只有真正进入交互模式时才创建根窗口。"""

    def __init__(self) -> None:
        """创建隐藏的 Tk 根窗口。

        Raises:
            FirstRunError: tkinter 不可用或根窗口创建失败。
        """
        try:
            import tkinter as tk
            from tkinter import filedialog, messagebox, ttk
        except (ImportError, ModuleNotFoundError) as exc:
            raise FirstRunError("当前环境没有可用的图形界面 tkinter") from exc
        try:
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
        except Exception as exc:
            raise FirstRunError(f"无法打开存储位置向导窗口: {exc}") from exc
        self._tk = tk
        self._filedialog = filedialog
        self._messagebox = messagebox
        self._ttk = ttk
        self._root: Any = root
        self._progress_window: Any = None
        self._progress_label: Any = None
        self._progress_bar: Any = None

    def _choose_directory(self) -> Path | None:
        """显示新存储根目录选择框。"""
        suggested = default_storage_root().parent
        initial = suggested if suggested.is_dir() else Path.home()
        selected = self._filedialog.askdirectory(
            parent=self._root,
            mustexist=True,
            initialdir=str(initial),
            title="选择 LioVault 存储目录（可新建文件夹）",
        )
        return Path(selected) if selected else None

    def choose(self, legacy: LegacyData) -> tuple[str, Path | None] | None:
        """显示旧数据选择或新目录选择。

        Args:
            legacy: 已发现的旧数据。

        Returns:
            tuple[str, Path | None] | None: ``migrate``、``fresh``、``keep`` 或取消。
        """
        if legacy.has_data:
            library = str(legacy.library) if legacy.library is not None else "未找到"
            message = (
                "检测到已有 LioVault 数据。\n\n"
                f"旧库: {library}\n"
                f"旧数据根: {legacy.data_root}\n\n"
                "选择“是”迁移到新目录，选择“否”继续使用旧位置，选择“取消”退出。"
            )
            answer = self._messagebox.askyesnocancel(
                "选择 LioVault 存储位置", message, parent=self._root
            )
            if answer is None:
                return None
            if not answer:
                return ("keep", None)
            selected = self._choose_directory()
            return ("migrate", selected) if selected is not None else None
        selected = self._choose_directory()
        return ("fresh", selected) if selected is not None else None

    def migration_progress(
        self,
        copied_bytes: int,
        total_bytes: int,
        copied_files: int,
        total_files: int,
    ) -> None:
        """更新迁移进度窗口并处理待显示事件。"""
        if self._progress_window is None:
            window = self._tk.Toplevel(self._root)
            window.title("正在迁移 LioVault 数据")
            window.transient(self._root)
            window.attributes("-topmost", True)
            window.protocol("WM_DELETE_WINDOW", lambda: None)
            label = self._tk.Label(window, text="正在准备迁移…")
            label.pack(padx=24, pady=(18, 8))
            bar = self._ttk.Progressbar(
                window,
                orient="horizontal",
                mode="determinate",
                maximum=max(total_bytes, 1),
                length=360,
            )
            bar.pack(padx=24, pady=(0, 18))
            self._progress_window = window
            self._progress_label = label
            self._progress_bar = bar
        self._progress_bar.configure(maximum=max(total_bytes, 1), value=copied_bytes)
        self._progress_label.configure(
            text=(
                f"已复制 {copied_bytes}/{total_bytes} 字节,"
                f"文件 {copied_files}/{total_files}"
            )
        )
        self._root.update_idletasks()

    def finish_migration(self) -> None:
        """关闭迁移进度窗口。"""
        if self._progress_window is not None:
            self._progress_window.destroy()
            self._progress_window = None
            self._progress_label = None
            self._progress_bar = None
            self._root.update_idletasks()

    def error(self, message: str) -> None:
        """显示可读错误。

        Args:
            message: 错误内容。
        """
        self._messagebox.showerror("LioVault 存储位置", message, parent=self._root)

    def close(self) -> None:
        """销毁根窗口及进度窗口。"""
        self.finish_migration()
        self._root.destroy()


__all__ = [
    "HEADROOM_BYTES",
    "STAGING_NAME",
    "STORAGE_DIRS",
    "FirstRunError",
    "LegacyData",
    "TkFirstRunUI",
    "default_storage_root",
    "discover_legacy",
    "ensure_layout",
    "migrate_legacy",
    "prepare_storage",
]
