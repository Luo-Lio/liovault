"""库位置:查询、迁移与接管(存储位置设置的后端)。

职责与边界:

- :meth:`LibraryLocationService.location` 返回当前库的路径、占用、可用空间与
  可写状态;占用按 ``SIZE_TTL_SECONDS`` 缓存在进程内,反复打开设置页不会每次
  遍历几十万文件;
- :meth:`start_migrate` 校验目标路径与磁盘余量,然后在后台线程复制、校验,
  成功后通过注入的 ``switch_root`` 回调做**活切换**(同一端口继续服务新库);
- :meth:`start_adopt` 接管一个已有库目录:只校验并切换,不复制、不读取该目录
  里的设置、任务或凭证;
- :meth:`start_storage_migrate` 复制存储根下的数据,成功后只写入重启生效的
  设置,当前进程继续使用旧根;
- 迁移/接管登记后先冻结任务队列:有活动任务时直接 409,期间新建任务返回
  ``TaskBlocked``;库迁移/接管结束或存储根迁移失败后解冻;
- 存储根迁移成功后保持冻结,等待程序重启;
- 同一时刻只允许一个迁移/接管任务,状态由 :meth:`job` 查询;取消与清理不做。

路径与复制规则(全部 fail-closed):

- 目标必须是绝对路径,不能是当前库、其父目录或子目录;
- 迁移目标必须不存在或为空目录,父目录可写,剩余空间至少为源库字节 + 512 MiB;
- 复制时遇到 symlink / junction / 其它 reparse point 直接失败,不跟随;
- 复制后核对相对路径集合、文件数、总字节数,并解析目标里的
  ``manifest.json`` / ``library.json``(存在时);
- 失败时旧库继续服务,设置不变,任务状态为 ``failed`` 并带错误原因。
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.library.library_json import LIBRARY_NAME, LibraryMarkError, read_library
from core.library.manifest import MANIFEST_NAME, read_manifest
from core.library.schema import IncompatibleLibrary
from core.timeutil import utc_now as _utc_now
from host.apps import free_bytes
from host.first_run import LegacyData, migrate_legacy
from host.logs import get_logger

#: 迁移要求目标额外留出的余量(清单、临时文件与写放大)。
HEADROOM_BYTES = 512 * 1024 * 1024

#: 库占用在进程内的缓存时长(秒)。设置页反复打开时不重复遍历。
SIZE_TTL_SECONDS = 60.0

#: 任务状态:空闲、复制中、校验中、完成、失败。
JOB_STATES = ("idle", "running", "verifying", "done", "failed")

#: 视为活动任务的状态(此时拒绝新的迁移/接管)。
ACTIVE_JOB_STATES = ("running", "verifying")

#: reparse point 属性(Windows junction / symlink 都带它)。
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class LibraryLocationError(RuntimeError):
    """存储位置操作的显式失败(带 HTTP 状态码,由服务层原样透出)。

    Attributes:
        status: 建议返回的 HTTP 状态码(400/403/404/409/500/507)。
    """

    def __init__(self, status: int, message: str) -> None:
        """保存状态码与人类可读的原因。

        Args:
            status: HTTP 状态码。
            message: 给界面看的中文原因。

        复杂度:
            时间/空间 O(1)。
        """
        super().__init__(message)
        self.status = int(status)


def _format_bytes(value: int) -> str:
    """把字节数格式化成一位小数的 GB/MB(1024 进制)。

    Args:
        value: 字节数。

    Returns:
        str: 形如 ``"21.8 GB"`` 或 ``"640.0 MB"``。

    复杂度:
        时间/空间 O(1)。
    """
    if value >= 1024 ** 3:
        return f"{value / (1024 ** 3):.1f} GB"
    return f"{value / (1024 ** 2):.1f} MB"


def _is_reparse_point(path: Path) -> bool:
    """判断路径本身是否是 symlink 或 Windows reparse point(不跟随目标)。

    Args:
        path: 待判断路径。

    Returns:
        bool: 是链接/reparse point 时为 ``True``;不存在或不可读时为 ``False``。

    复杂度:
        时间/空间 O(1)。
    """
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(_FILE_ATTRIBUTE_REPARSE_POINT and attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _normalized(path: str | os.PathLike[str]) -> str:
    """返回用于比较的规范化绝对路径(解析链接,统一大小写)。

    Args:
        path: 任意路径。

    Returns:
        str: ``realpath`` 后再 ``normcase`` 的字符串。

    复杂度:
        时间 O(路径长度),空间 O(路径长度)。
    """
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def _same_or_within(root: str, candidate: str) -> bool:
    """判断 ``candidate`` 是否等于 ``root`` 或位于其下。

    Args:
        root: 已规范化的根路径。
        candidate: 已规范化的候选路径。

    Returns:
        bool: 在根内(含相等)为 ``True``。

    复杂度:
        时间/空间 O(路径长度)。
    """
    return candidate == root or candidate.startswith(root + os.sep)


def _parse_local_path(raw: object, field: str) -> Path:
    """校验并归一化用户提交的本地路径。

    Args:
        raw: 请求体里的路径值。
        field: 字段名(用于错误文案)。

    Returns:
        Path: 绝对路径(``..`` 已归一化,不解析链接)。

    Raises:
        LibraryLocationError: 非字符串、空串、含 NUL/控制字符或不是绝对路径(400)。

    复杂度:
        时间/空间 O(路径长度)。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise LibraryLocationError(400, f"{field} 必须是非空字符串")
    text = raw.strip()
    if "\x00" in text or any(ord(character) < 0x20 or ord(character) == 0x7F for character in text):
        raise LibraryLocationError(400, f"{field} 含 NUL 或控制字符")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise LibraryLocationError(400, f"{field} 必须是绝对路径")
    return Path(os.path.abspath(str(path)))


def _scan_tree(
    root: Path,
    *,
    on_reparse: str,
) -> tuple[dict[str, int], list[str]]:
    """扫描目录树,返回文件相对路径→字节数与目录相对路径列表。

    Args:
        root: 待扫描目录。
        on_reparse: ``"fail"`` 遇到链接/reparse point 抛 400;``"skip"`` 跳过。

    Returns:
        tuple[dict[str, int], list[str]]: ``(文件表, 目录列表)``,相对路径用
        POSIX 分隔符。

    Raises:
        LibraryLocationError: 目录不可读、遇到不支持的条目类型,或
            ``on_reparse="fail"`` 时遇到链接/reparse point。

    复杂度:
        时间 O(文件数 + 目录数),空间 O(文件数 + 目录数)。
    """
    files: dict[str, int] = {}
    directories: list[str] = []
    if _is_reparse_point(root):
        if on_reparse == "fail":
            raise LibraryLocationError(400, f"库目录是链接或 reparse point: {root}")
        return files, directories
    pending: list[tuple[Path, str]] = [(root, "")]
    while pending:
        directory, relative = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError as exc:
            raise LibraryLocationError(400, f"无法读取目录 {directory}: {exc}") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            child = f"{relative}/{entry.name}" if relative else entry.name
            if _is_reparse_point(entry_path):
                if on_reparse == "fail":
                    raise LibraryLocationError(400, f"库内包含链接或 reparse point: {entry_path}")
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    directories.append(child)
                    pending.append((entry_path, child))
                elif entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    files[child] = int(info.st_size)
                else:
                    raise LibraryLocationError(400, f"库内包含不支持的条目类型: {entry_path}")
            except OSError as exc:
                raise LibraryLocationError(400, f"无法读取 {entry_path}: {exc}") from exc
    return files, directories


def _copy_file(source: Path, target: Path) -> None:
    """复制单个普通文件(整档流式复制,不跟随链接)。

    Args:
        source: 源文件。
        target: 目标文件(父目录已建)。

    Raises:
        OSError: 读取或写入失败。

    复杂度:
        时间 O(文件字节数),空间 O(缓冲区)。
    """
    with open(source, "rb") as reader, open(target, "wb") as writer:
        shutil.copyfileobj(reader, writer, 1024 * 1024)


def _validate_library_markers(root: Path, *, status: int) -> None:
    """解析库目录里的 ``manifest.json`` / ``library.json``(存在时)。

    Args:
        root: 库根目录。
        status: 失败时使用的 HTTP 状态码。

    Raises:
        LibraryLocationError: 标记文件存在但无法解析,或 schema 不兼容。
    """
    manifest_path = root / MANIFEST_NAME
    if manifest_path.is_file():
        try:
            read_manifest(root)
        except (OSError, ValueError, IncompatibleLibrary) as exc:
            raise LibraryLocationError(status, f"目标库的 {MANIFEST_NAME} 无法解析: {exc}") from exc
    library_path = root / LIBRARY_NAME
    if library_path.is_file():
        try:
            read_library(root)
        except (OSError, ValueError, LibraryMarkError, IncompatibleLibrary) as exc:
            raise LibraryLocationError(status, f"目标库的 {LIBRARY_NAME} 无法解析: {exc}") from exc


class LibraryLocationService:
    """当前库位置与迁移/接管任务的可复用服务。

    Args:
        current_root: ``() -> Path``,每次调用读当前运行中的库根。
        switch_root: ``(Path) -> None``,把一个已完成/已验证的库切换为运行库;
            由 :class:`host.launcher.Launcher` 提供,负责同端口活切换与写设置。
        current_storage_root: ``() -> Path``;未提供时存储根迁移不可用。
        save_storage_migration: ``(Path, Path | None) -> None``;只写入目标存储根
            与可选的新库根设置,不切换当前进程路径。
        tasks_provider: ``() -> TaskManager | None``,返回当前运行中的任务管理器;
            用于检查活动任务与迁移期间冻结新任务。
        size_ttl: 库占用缓存秒数;``0`` 表示每次都重新统计(仅测试用)。
    """

    def __init__(
        self,
        *,
        current_root: Callable[[], Path],
        switch_root: Callable[[Path], None],
        current_storage_root: Callable[[], Path] | None = None,
        save_storage_migration: Callable[[Path, Path | None], None] | None = None,
        tasks_provider: Callable[[], Any] | None = None,
        size_ttl: float = SIZE_TTL_SECONDS,
    ) -> None:
        """登记回调与初始任务状态。

        Args:
            current_root: 见类 docstring。
            switch_root: 见类 docstring。
            current_storage_root: 见类 docstring。
            save_storage_migration: 见类 docstring。
            tasks_provider: 见类 docstring。
            size_ttl: 占用缓存秒数。

        复杂度:
            时间/空间 O(1)。
        """
        self._current_root = current_root
        self._switch_root = switch_root
        self._current_storage_root = current_storage_root
        self._save_storage_migration = save_storage_migration
        self._tasks_provider = tasks_provider
        self._tasks_lock = threading.Lock()
        self._blocked_tasks: Any = None
        self._size_ttl = max(0.0, float(size_ttl))
        self._job_lock = threading.Lock()
        self._job: dict[str, Any] = self._idle_job()
        self._size_lock = threading.Lock()
        self._size_scan_lock = threading.Lock()
        self._size_cache: tuple[str, float, int] | None = None
        self._storage_size_cache: tuple[str, str, float, int] | None = None

    # --- 查询 -----------------------------------------------------------------

    def location(self) -> dict[str, Any]:
        """返回当前库位置、占用、可用空间与可写状态。

        Returns:
            dict: 当前库和存储根的位置、占用、可用空间与状态;库不存在时
            ``libraryBytes`` 为 0。

        复杂度:
            时间 O(首次遍历的文件数;命中缓存后 O(1)),空间 O(1)。
        """
        root = Path(self._current_root())
        exists = root.is_dir()
        library_bytes = 0
        if exists:
            try:
                library_bytes = self.library_bytes()
            except (OSError, LibraryLocationError):
                library_bytes = 0
        mark = None
        if exists:
            try:
                mark = read_library(root)
            except (OSError, ValueError, LibraryMarkError, IncompatibleLibrary):
                mark = None
        storage_root = (
            Path(self._current_storage_root())
            if self._current_storage_root is not None
            else None
        )
        storage_bytes = 0
        if storage_root is not None:
            try:
                storage_bytes = self.storage_bytes()
            except (OSError, LibraryLocationError):
                storage_bytes = 0
        return {
            "path": str(root),
            "exists": exists,
            "libraryBytes": library_bytes,
            "storageRoot": str(storage_root) if storage_root is not None else None,
            "storageBytes": storage_bytes,
            "freeBytes": free_bytes(root),
            "writable": bool(exists and os.access(root, os.W_OK)),
            "isLibrary": bool(
                (root / MANIFEST_NAME).is_file() or (root / LIBRARY_NAME).is_file()
            ),
            "libraryId": mark.library_id if mark is not None else None,
        }

    def storage_bytes(self, *, refresh: bool = False) -> int:
        """统计将随存储根迁移的目录占用,进程内缓存。"""
        if self._current_storage_root is None:
            return 0
        storage = Path(self._current_storage_root())
        library = Path(self._current_root())
        library_in_storage = self._library_is_in_storage(storage, library)
        storage_key = _normalized(storage)
        library_key = _normalized(library) if library_in_storage else ""
        now = time.monotonic()
        with self._size_lock:
            cached = self._storage_size_cache
        if (
            not refresh
            and cached is not None
            and cached[0] == storage_key
            and cached[1] == library_key
            and now - cached[2] <= self._size_ttl
        ):
            return cached[3]

        with self._size_scan_lock:
            with self._size_lock:
                cached = self._storage_size_cache
            if (
                not refresh
                and cached is not None
                and cached[0] == storage_key
                and cached[1] == library_key
                and time.monotonic() - cached[2] <= self._size_ttl
            ):
                return cached[3]
            roots = [storage / name for name in ("data", "plugins", "updates")]
            if library_in_storage:
                roots.append(library)
            total = 0
            for root in roots:
                if root.is_dir():
                    files, _directories = _scan_tree(root, on_reparse="skip")
                    total += sum(files.values())
            with self._size_lock:
                self._storage_size_cache = (
                    storage_key,
                    library_key,
                    time.monotonic(),
                    total,
            )
            return total

    @staticmethod
    def _library_is_in_storage(storage: Path, library: Path) -> bool:
        storage_norm = _normalized(storage)
        library_norm = _normalized(library)
        return library_norm != storage_norm and _same_or_within(
            storage_norm, library_norm
        )

    def invalidate_size_cache(self) -> None:
        """清空库与存储根占用缓存,供清理删除文件后立即刷新统计。"""
        with self._size_lock:
            self._size_cache = None
            self._storage_size_cache = None

    def library_bytes(self, *, refresh: bool = False) -> int:
        """统计当前库普通文件的总字节数(不跟随链接,进程内缓存)。

        Args:
            refresh: 为 ``True`` 时忽略缓存重新统计(迁移前的空间校验用)。

        Returns:
            int: 总字节数;库不存在时为 0。

        复杂度:
            时间 O(文件数)(仅缓存失效或 ``refresh`` 时遍历),空间 O(文件数)。
        """
        root = Path(self._current_root())
        if not root.is_dir():
            return 0
        key = _normalized(root)
        now = time.monotonic()
        with self._size_lock:
            cached = self._size_cache
        if (
            not refresh
            and cached is not None
            and cached[0] == key
            and now - cached[1] <= self._size_ttl
        ):
            return cached[2]
        # 同一时刻只让一个线程真正遍历;排队者拿到新缓存后直接返回。
        with self._size_scan_lock:
            with self._size_lock:
                cached = self._size_cache
            if (
                not refresh
                and cached is not None
                and cached[0] == key
                and time.monotonic() - cached[1] <= self._size_ttl
            ):
                return cached[2]
            files, _directories = _scan_tree(root, on_reparse="skip")
            total = sum(files.values())
            with self._size_lock:
                self._size_cache = (key, time.monotonic(), total)
            return total

    def job(self) -> dict[str, Any]:
        """返回当前/最近一次迁移或接管任务的快照。

        Returns:
            dict: ``{"state","kind","source","target","copiedBytes","totalBytes",
            "copiedFiles","totalFiles","error","startedAt","finishedAt",
            "restartRequired"}``。

        复杂度:
            时间/空间 O(1)。
        """
        with self._job_lock:
            return dict(self._job)

    # --- 动作 -----------------------------------------------------------------

    def start_migrate(self, target: object) -> dict[str, Any]:
        """校验目标后启动后台迁移,立即返回任务快照。

        Args:
            target: 目标目录(绝对路径;不存在或为空目录)。

        Returns:
            dict: :meth:`job` 的新任务快照。

        Raises:
            LibraryLocationError: 400(路径不合法)、409(已有任务)、
                507(空间不足)。

        复杂度:
            时间 O(源库文件数)(空间校验),空间 O(1);复制在校验通过后的后台线程。
        """
        self._ensure_idle()
        source = Path(self._current_root())
        destination = self._validate_migration_target(target, source)
        # 用缓存口径:设置页打开时刚统计过;此时又冻结了任务队列,库不再增长。
        # 重新遍历几十万文件会让请求线程卡住,收益只有几分钟的精度。
        source_bytes = self.library_bytes()
        free = self._free_bytes_at(destination)
        required = source_bytes + HEADROOM_BYTES
        if free < required:
            raise LibraryLocationError(
                507,
                f"空间不足:迁移需要约 {_format_bytes(required)},"
                f"目标可用 {_format_bytes(free)}",
            )
        snapshot = self._begin_job("migrate", source, destination)
        threading.Thread(
            target=self._run_migrate,
            args=(source, destination),
            name="library-migrate",
            daemon=True,
        ).start()
        return snapshot

    def start_adopt(self, path: object) -> dict[str, Any]:
        """校验目录是库后启动接管(不复制),立即返回任务快照。

        Args:
            path: 已有库目录(绝对路径)。

        Returns:
            dict: :meth:`job` 的新任务快照。

        Raises:
            LibraryLocationError: 400(路径不合法/不是库/不可写)、409(已有任务)。

        复杂度:
            时间 O(库标记大小),空间 O(1)。
        """
        self._ensure_idle()
        source = Path(self._current_root())
        destination = self._validate_adopt_path(path, source)
        snapshot = self._begin_job("adopt", source, destination)
        threading.Thread(
            target=self._run_adopt,
            args=(destination,),
            name="library-adopt",
            daemon=True,
        ).start()
        return snapshot

    def start_storage_migrate(self, target: object) -> dict[str, Any]:
        """复制当前存储根的数据到新位置,成功后要求重启生效。"""
        if (
            self._current_storage_root is None
            or self._save_storage_migration is None
        ):
            raise LibraryLocationError(503, "本实例未装配存储根迁移能力")
        self._ensure_idle()
        source = Path(self._current_storage_root())
        current_library = Path(self._current_root())
        library_is_pinned = self._library_is_in_storage(source, current_library)
        legacy = self._storage_migration_data(source, current_library)
        names = [name for name, _path in legacy.sources]
        if legacy.library is not None:
            names.append("library-root")
        destination = self._validate_storage_target(target, source, names)

        source_bytes = 0
        source_files = 0
        roots = ([legacy.library] if legacy.library is not None else []) + [
            path for _name, path in legacy.sources
        ]
        for root in roots:
            files, _directories = _scan_tree(root, on_reparse="fail")
            source_bytes += sum(files.values())
            source_files += len(files)
        free = self._free_bytes_at(destination)
        required = source_bytes + HEADROOM_BYTES
        if free < required:
            raise LibraryLocationError(
                507,
                f"空间不足:迁移需要约 {_format_bytes(required)},"
                f"目标可用 {_format_bytes(free)}",
            )

        self._begin_job(
            "storage-migrate",
            source,
            destination,
            block_reason="存储根迁移进行中,暂不能开始新的下载任务",
        )
        self._update_job(
            totalBytes=source_bytes,
            totalFiles=source_files,
            copiedBytes=0,
            copiedFiles=0,
        )
        new_library = destination / "library-root" if library_is_pinned else None
        snapshot = self.job()
        threading.Thread(
            target=self._run_storage_migrate,
            args=(legacy, destination, new_library),
            name="storage-root-migrate",
            daemon=True,
        ).start()
        return snapshot

    def open_location(self) -> None:
        """在系统资源管理器里打开当前库目录。

        Raises:
            LibraryLocationError: 404(库目录不存在)、503(无法调用系统打开方式)。

        复杂度:
            时间 O(启动外部程序),空间 O(1)。
        """
        root = Path(self._current_root())
        if not root.is_dir():
            raise LibraryLocationError(404, "库目录不存在")
        try:
            startfile = getattr(os, "startfile", None)
            if os.name == "nt" and callable(startfile):
                startfile(str(root))
            else:
                subprocess.Popen(
                    ["xdg-open", str(root)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except OSError as exc:
            raise LibraryLocationError(503, f"无法打开库目录: {exc}") from exc

    # --- 内部:任务状态 -------------------------------------------------------

    @staticmethod
    def _idle_job() -> dict[str, Any]:
        """构造空闲任务文档。

        Returns:
            dict: 初始字段齐全的任务快照。

        复杂度:
            时间/空间 O(1)。
        """
        return {
            "state": "idle",
            "kind": None,
            "source": None,
            "target": None,
            "copiedBytes": 0,
            "totalBytes": 0,
            "copiedFiles": 0,
            "totalFiles": 0,
            "error": None,
            "startedAt": None,
            "finishedAt": None,
            "restartRequired": False,
        }

    def _ensure_idle(self) -> None:
        """有活动任务时拒绝新任务。

        Raises:
            LibraryLocationError: 已有迁移/接管在跑(409)。

        复杂度:
            时间/空间 O(1)。
        """
        with self._job_lock:
            state = self._job.get("state")
        if state in ACTIVE_JOB_STATES:
            raise LibraryLocationError(409, "已有存储迁移或接管任务在进行")

    def _begin_job(
        self,
        kind: str,
        source: Path,
        target: Path,
        *,
        block_reason: str = "库迁移或接管进行中,暂不能开始新的下载任务",
    ) -> dict[str, Any]:
        """登记新任务、冻结任务队列,并确认没有活动下载任务。

        先登记再冻结:HTTP 线程上冻结返回后,``TaskManager.start`` 的登记路径
        会看到冻结标记,不会再有新任务写进旧库。冻结后再查一次活动任务,拦住
        冻结前已经开始的下载。

        Args:
            kind: ``migrate`` 或 ``adopt``。
            source: 原库路径。
            target: 新库路径。

        Returns:
            dict: 新任务快照。

        Raises:
            LibraryLocationError: 已有活动迁移/接管(409),或有下载任务在跑(409)。

        复杂度:
            时间 O(任务数),空间 O(1)。
        """
        with self._job_lock:
            if self._job.get("state") in ACTIVE_JOB_STATES:
                raise LibraryLocationError(409, "已有存储迁移或接管任务在进行")
            if self._tasks_provider is not None:
                manager = self._tasks_provider()
                if manager is not None and getattr(manager, "blocked_reason", None) is not None:
                    raise LibraryLocationError(409, "任务队列已冻结，无法同时运行库迁移或接管")
            self._job = {
                **self._idle_job(),
                "state": "running",
                "kind": kind,
                "source": str(source),
                "target": str(target),
                "startedAt": _utc_now(),
            }
            snapshot = dict(self._job)
        self._set_tasks_blocked(block_reason)
        try:
            active = self._has_active_tasks()
        except BaseException as exc:
            self._finish_job("failed", error=str(exc).strip() or type(exc).__name__)
            raise
        if active:
            message = "有下载任务正在进行,请完成或取消后再迁移或接管"
            self._finish_job("failed", error=message)
            raise LibraryLocationError(409, message)
        return snapshot

    def _has_active_tasks(self) -> bool:
        """判断被冻结的任务管理器里是否有活动任务。

        Returns:
            bool: 有 ``pending`` / ``running`` 任务时为 ``True``。

        复杂度:
            时间 O(任务数),空间 O(1)。
        """
        with self._tasks_lock:
            manager = self._blocked_tasks
        if manager is None and self._tasks_provider is not None:
            manager = self._tasks_provider()
        if manager is None:
            return False
        checker = getattr(manager, "has_active_tasks", None)
        if callable(checker):
            return bool(checker())
        # 兼容只暴露 list() 的测试替身。
        return any(
            getattr(record, "state", None) in ("pending", "running")
            or getattr(getattr(record, "state", None), "value", None)
            in ("pending", "running")
            for record in manager.list()
        )

    def _set_tasks_blocked(self, reason: str | None) -> None:
        """冻结或解冻任务队列(记住被冻结的那个管理器,切换后也能解冻)。

        Args:
            reason: 冻结原因;``None`` 表示解冻。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        with self._tasks_lock:
            if reason is None:
                manager = self._blocked_tasks
                self._blocked_tasks = None
            else:
                manager = (
                    self._tasks_provider() if self._tasks_provider is not None else None
                )
                self._blocked_tasks = manager
        if manager is not None:
            manager.set_blocked(reason)

    def _update_job(self, **changes: Any) -> None:
        """原子更新任务字段。

        Args:
            **changes: 要覆盖的字段。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        with self._job_lock:
            self._job = {**self._job, **changes}

    def _finish_job(
        self,
        state: str,
        error: str | None = None,
        *,
        restart_required: bool = False,
        unblock_tasks: bool = True,
    ) -> None:
        """把任务置为终态,按调用方要求保留或解冻任务队列。

        Args:
            state: ``done`` 或 ``failed``。
            error: 失败原因;成功为 ``None``。
            restart_required: 成功后是否要求重启生效。
            unblock_tasks: 是否清除任务队列冻结状态。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        with self._job_lock:
            self._job = {
                **self._job,
                "state": state,
                "error": error,
                "finishedAt": _utc_now(),
                "restartRequired": restart_required,
            }
        if unblock_tasks:
            self._set_tasks_blocked(None)

    # --- 内部:校验 -----------------------------------------------------------

    def _validate_migration_target(self, raw: object, source: Path) -> Path:
        """校验迁移目标(绝对路径、空目录、非当前库/父/子、可写、非链接)。

        Args:
            raw: 请求体里的目标路径。
            source: 当前库根。

        Returns:
            Path: 归一化后的目标路径。

        Raises:
            LibraryLocationError: 任一条件不满足(400)。

        复杂度:
            时间 O(路径长度 + 目标目录条目数),空间 O(1)。
        """
        target = _parse_local_path(raw, "target")
        source_norm = _normalized(source)
        target_norm = _normalized(target)
        if _same_or_within(source_norm, target_norm):
            raise LibraryLocationError(400, "目标不能是当前库或当前库的子目录")
        if _same_or_within(target_norm, source_norm):
            raise LibraryLocationError(400, "目标不能是当前库的父目录")
        if _is_reparse_point(source):
            raise LibraryLocationError(400, f"当前库目录是链接或 reparse point: {source}")
        if _is_reparse_point(target):
            raise LibraryLocationError(400, f"目标路径是链接或 reparse point: {target}")
        parent = target.parent
        if not parent.is_dir():
            raise LibraryLocationError(400, f"目标父目录不存在: {parent}")
        if _is_reparse_point(parent):
            raise LibraryLocationError(400, f"目标父目录是链接或 reparse point: {parent}")
        if target.exists():
            if not target.is_dir():
                raise LibraryLocationError(400, f"目标不是目录: {target}")
            try:
                non_empty = next(iter(os.scandir(target)), None) is not None
            except OSError as exc:
                raise LibraryLocationError(400, f"无法读取目标目录: {exc}") from exc
            if non_empty:
                raise LibraryLocationError(400, "目标目录必须为空")
        if not os.access(parent, os.W_OK):
            raise LibraryLocationError(400, f"目标父目录不可写: {parent}")
        if target.exists() and not os.access(target, os.W_OK):
            raise LibraryLocationError(400, f"目标目录不可写: {target}")
        return target

    def _storage_migration_data(
        self, storage_root: Path, library_root: Path
    ) -> LegacyData:
        """为存储根迁移构造只含可迁移目录的旧数据快照。"""
        if os.path.lexists(storage_root) and (
            _is_reparse_point(storage_root) or not storage_root.is_dir()
        ):
            raise LibraryLocationError(400, f"当前存储根不是普通目录: {storage_root}")

        library: Path | None = None
        if self._library_is_in_storage(storage_root, library_root) and os.path.lexists(
            library_root
        ):
            if _is_reparse_point(library_root) or not library_root.is_dir():
                raise LibraryLocationError(400, f"当前库目录不是普通目录: {library_root}")
            library = library_root

        sources: list[tuple[str, Path]] = []
        for name in ("data", "plugins", "updates"):
            source = storage_root / name
            if not os.path.lexists(source):
                continue
            if _is_reparse_point(source) or not source.is_dir():
                raise LibraryLocationError(400, f"存储目录不是普通目录: {source}")
            sources.append((name, source))
        return LegacyData(library=library, data_root=storage_root, sources=tuple(sources))

    def _validate_storage_target(
        self, raw: object, source: Path, child_names: list[str]
    ) -> Path:
        """校验存储根目标及所有将写入的顶层目录。"""
        target = _parse_local_path(raw, "target")
        source_norm = _normalized(source)
        target_norm = _normalized(target)
        if _same_or_within(source_norm, target_norm) or _same_or_within(
            target_norm, source_norm
        ):
            raise LibraryLocationError(400, "目标不能与当前存储根互相包含")
        if _is_reparse_point(source):
            raise LibraryLocationError(400, f"当前存储根是链接或 reparse point: {source}")
        if _is_reparse_point(target):
            raise LibraryLocationError(400, f"目标路径是链接或 reparse point: {target}")

        parent = target.parent
        if not parent.is_dir():
            raise LibraryLocationError(400, f"目标父目录不存在: {parent}")
        if _is_reparse_point(parent):
            raise LibraryLocationError(400, f"目标父目录是链接或 reparse point: {parent}")
        if not os.access(parent, os.W_OK):
            raise LibraryLocationError(400, f"目标父目录不可写: {parent}")

        if target.exists():
            if not target.is_dir():
                raise LibraryLocationError(400, f"目标不是目录: {target}")
            if not os.access(target, os.W_OK):
                raise LibraryLocationError(400, f"目标目录不可写: {target}")
            allowed = set(child_names)
            try:
                entries = list(os.scandir(target))
            except OSError as exc:
                raise LibraryLocationError(400, f"无法读取目标目录: {exc}") from exc
            for entry in entries:
                child = Path(entry.path)
                if entry.name not in allowed:
                    raise LibraryLocationError(400, "目标目录必须为空或只包含将迁移的空子目录")
                if _is_reparse_point(child):
                    raise LibraryLocationError(
                        400, f"目标子目录是链接或 reparse point: {child}"
                    )
                if not child.is_dir():
                    raise LibraryLocationError(400, f"目标子目录不是目录: {child}")
                try:
                    non_empty = next(iter(os.scandir(child)), None) is not None
                except OSError as exc:
                    raise LibraryLocationError(400, f"无法读取目标子目录: {exc}") from exc
                if non_empty:
                    raise LibraryLocationError(400, f"目标子目录必须为空: {child}")
        return target

    def _validate_adopt_path(self, raw: object, source: Path) -> Path:
        """校验接管目录(存在、是库、非当前库/父/子、可写)。

        Args:
            raw: 请求体里的目录路径。
            source: 当前库根。

        Returns:
            Path: 归一化后的目录路径。

        Raises:
            LibraryLocationError: 任一条件不满足(400/404)。

        复杂度:
            时间 O(库标记大小),空间 O(1)。
        """
        target = _parse_local_path(raw, "path")
        source_norm = _normalized(source)
        target_norm = _normalized(target)
        if target_norm == source_norm:
            raise LibraryLocationError(400, "该目录已经是当前库")
        if _same_or_within(source_norm, target_norm):
            raise LibraryLocationError(400, "不能接管当前库的子目录")
        if _same_or_within(target_norm, source_norm):
            raise LibraryLocationError(400, "不能接管当前库的父目录")
        if not target.exists():
            raise LibraryLocationError(404, f"目录不存在: {target}")
        if not target.is_dir():
            raise LibraryLocationError(400, f"路径不是目录: {target}")
        if _is_reparse_point(target):
            raise LibraryLocationError(400, f"目录是链接或 reparse point: {target}")
        has_marker = (target / MANIFEST_NAME).is_file() or (target / LIBRARY_NAME).is_file()
        if not has_marker:
            raise LibraryLocationError(400, "不是 LioVault 库目录(缺少 manifest.json 或 library.json)")
        _validate_library_markers(target, status=400)
        if not os.access(target, os.W_OK):
            raise LibraryLocationError(400, f"目录不可写: {target}")
        return target

    def _free_bytes_at(self, target: Path) -> int:
        """取目标路径所在磁盘的可用空间。

        Args:
            target: 目标目录或其父目录。

        Returns:
            int: 可用字节数。

        Raises:
            LibraryLocationError: 无法读取磁盘信息(400)。

        复杂度:
            时间 O(路径深度),空间 O(1)。
        """
        probe = target if target.exists() else target.parent
        try:
            return int(shutil.disk_usage(probe).free)
        except OSError as exc:
            raise LibraryLocationError(400, f"无法读取目标磁盘剩余空间: {exc}") from exc

    # --- 内部:后台执行 -------------------------------------------------------

    def _run_storage_migrate(
        self,
        legacy: LegacyData,
        target: Path,
        new_library_root: Path | None,
    ) -> None:
        """调用首次启动迁移器复制并校验,只写设置,不切换当前进程根。"""
        try:
            def progress(
                copied_bytes: int,
                total_bytes: int,
                copied_files: int,
                total_files: int,
            ) -> None:
                self._update_job(
                    copiedBytes=copied_bytes,
                    totalBytes=total_bytes,
                    copiedFiles=copied_files,
                    totalFiles=total_files,
                )

            migrate_legacy(legacy, target, progress=progress)
            target.mkdir(parents=True, exist_ok=True)
            self._update_job(state="verifying")
            self._set_tasks_blocked(
                "存储根迁移已完成,请重启程序后生效;暂不能开始新的下载任务"
            )
            save_migration = self._save_storage_migration
            if save_migration is None:
                raise LibraryLocationError(503, "本实例未装配存储根迁移设置回调")
            save_migration(target, new_library_root)
            self._finish_job("done", restart_required=True, unblock_tasks=False)
            get_logger("host").info("存储根迁移完成,重启后生效: %s -> %s", legacy.data_root, target)
        except BaseException as exc:
            error = str(exc).strip() or type(exc).__name__
            self._finish_job("failed", error=error)
            get_logger("host").warning("存储根迁移失败: %s", error)

    def _run_migrate(self, source: Path, target: Path) -> None:
        """后台迁移:全量扫描 → 复制 → 校验 → 活切换。

        Args:
            source: 当前库根。
            target: 已校验的空目标目录。

        Returns:
            None. 结果写进任务状态。

        复杂度:
            时间 O(文件总字节数 + 文件数),空间 O(文件数 + 目录数)。
        """
        try:
            files, directories = _scan_tree(source, on_reparse="fail")
            total_bytes = sum(files.values())
            self._update_job(
                totalBytes=total_bytes,
                totalFiles=len(files),
                copiedBytes=0,
                copiedFiles=0,
            )
            target.mkdir(parents=True, exist_ok=True)
            for relative in directories:
                (target / relative).mkdir(parents=True, exist_ok=True)
            copied_bytes = 0
            copied_files = 0
            for copied_files, (relative, size) in enumerate(files.items(), start=1):
                source_file = source / relative
                target_file = target / relative
                target_file.parent.mkdir(parents=True, exist_ok=True)
                _copy_file(source_file, target_file)
                # 边复制边核对目标字节数；目标由本进程新建，不再整树重扫一遍。
                actual = os.stat(target_file, follow_symlinks=False).st_size
                if actual != size:
                    raise LibraryLocationError(
                        500,
                        f"迁移校验失败: {relative} 字节数不符(源 {size},目标 {actual})",
                    )
                copied_bytes += size
                self._update_job(copiedBytes=copied_bytes, copiedFiles=copied_files)

            self._update_job(state="verifying")
            if copied_files != len(files) or copied_bytes != total_bytes:
                raise LibraryLocationError(
                    500,
                    "迁移校验失败:文件数或总字节数与源库不一致",
                )
            _validate_library_markers(target, status=500)
            self._switch_root(target)
            self._finish_job("done")
            get_logger("host").info("库迁移完成: %s -> %s", source, target)
        except BaseException as exc:
            error = str(exc).strip() or type(exc).__name__
            self._finish_job("failed", error=error)
            get_logger("host").warning("库迁移失败: %s", error)

    def _run_adopt(self, target: Path) -> None:
        """后台接管:校验已做过,直接活切换并写任务状态。

        Args:
            target: 已确认是库的目录。

        Returns:
            None. 结果写进任务状态。

        复杂度:
            时间 O(启动新服务),空间 O(1)。
        """
        try:
            self._update_job(state="verifying")
            self._switch_root(target)
            self._finish_job("done")
            get_logger("host").info("已接管库目录: %s", target)
        except BaseException as exc:
            error = str(exc).strip() or type(exc).__name__
            self._finish_job("failed", error=error)
            get_logger("host").warning("接管库目录失败: %s", error)


__all__ = [
    "HEADROOM_BYTES",
    "JOB_STATES",
    "SIZE_TTL_SECONDS",
    "LibraryLocationError",
    "LibraryLocationService",
]
