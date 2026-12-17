"""残留资源清理:扫描规划、安全校验与执行。

清理对象限定在库内已知的残余产物:

- 游戏索引目录中的旧版本索引与孤儿索引:保留清单当前索引以及编号低于当前索引的
  最近 :data:`CLEANUP_KEEP_INDEX` 个旧版本;编号高于当前索引的 ``gNNNN.json``
  视为失败提交遗留的孤儿索引,一并删除。孤儿游戏目录(存在目录但清单未登记)下
  的索引全部视为孤儿;
- 不被任何保留索引引用、也不被 ``derived/view/overlay.json`` 引用的
  ``<game>/assets/`` 资产,以及删除后变空的资产子目录;
- 游戏内 ``.next`` 派生暂存(与 :class:`core.library.writer.GenerationWriter`
  的恢复语义一致:事务标记身份与当前清单匹配时物化,否则删除)与库根
  ``.staging`` 暂存目录;
- 已知命名模式的写入临时文件(``.<name>.<uuid>.part``、``*.tmp``、
  ``*.part-<uuid>``)。下载缓存不在库根内,不在此模块处理范围。

所有删除路径都做库根内相对路径、链接/重解析点及普通文件检查;保留索引引用的
资产必须存在且字节数一致,否则该游戏拒绝清理。资产比较键按
:func:`core.library.paths.size_table_key` 折叠,删除路径保留磁盘真实大小写。
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.library.layout import active_game_root
from core.library.manifest import read_manifest
from core.library.paths import normalize_relative, size_table_key
from core.library.schema import GenerationIndex, IncompatibleLibrary, Manifest
from core.library.writer import STAGING_DIR, GenerationWriter

#: 清理时保留的旧索引版本个数(不含当前索引)。
CLEANUP_KEEP_INDEX = 3

#: 游戏内派生暂存目录名。
NEXT_DIR = ".next"

#: 版本化索引文件名的代际部分。
_GENERATION_NAME = re.compile(r"(g\d+)\.json\Z")

#: 事务标记中的摘要格式。
_SHA256_HEX = re.compile(r"[0-9a-f]{64}\Z")

#: 库根下不作为孤儿游戏目录扫描的保留名称。
_RESERVED_TOP_LEVEL = frozenset(
    {
        ".locks",
        STAGING_DIR,
        "generations",
        "derived",
        "assets",
        "data",
        "plugins",
        "updates",
    }
)

#: 孤儿目录要像游戏目录才纳入清理预览。
_GAME_DIR_MARKERS = ("index", "assets", NEXT_DIR, "derived", "view")

_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class CleanupError(RuntimeError):
    """清理计划无法安全生成或执行。"""


class CleanupApplyError(CleanupError):
    """清理执行中途失败;附带已完成动作的计数,供结果文档如实展示。"""

    def __init__(
        self,
        message: str,
        *,
        removed_files: int = 0,
        removed_dirs: int = 0,
        freed_bytes: int = 0,
    ) -> None:
        super().__init__(message)
        self.removed_files = int(removed_files)
        self.removed_dirs = int(removed_dirs)
        self.freed_bytes = int(freed_bytes)


@dataclass(frozen=True)
class GameCleanupPlan:
    """单个游戏残留资源的清理计划(全部为库根相对 POSIX 路径)。"""

    game: str
    kind: str
    active: str | None
    kept_indexes: tuple[str, ...]
    recover_staging: bool
    staging_mode: str
    index_files: tuple[str, ...]
    asset_files: tuple[str, ...]
    temp_files: tuple[str, ...]
    staging_files: tuple[str, ...]
    staging_dirs: tuple[str, ...]
    asset_dirs: tuple[str, ...]
    freed_bytes: int

    @property
    def counts(self) -> dict[str, int]:
        """返回按类别统计的文件数与目录数。"""
        dirs = len(self.asset_dirs) + len(self.staging_dirs)
        return {
            "indexes": len(self.index_files),
            "assets": len(self.asset_files),
            "staging": len(self.staging_files),
            "temp": len(self.temp_files),
            "dirs": dirs,
        }

    @property
    def planned_files(self) -> int:
        """计划处理(删除或从暂存移出)的文件总数。"""
        return (
            len(self.index_files)
            + len(self.asset_files)
            + len(self.temp_files)
            + len(self.staging_files)
        )

    @property
    def dirs_count(self) -> int:
        """计划移除的目录总数。"""
        return len(self.asset_dirs) + len(self.staging_dirs)

    @property
    def has_work(self) -> bool:
        """计划是否包含任何可清理项。"""
        return bool(self.planned_files or self.dirs_count)


@dataclass(frozen=True)
class LibraryCleanupPlan:
    """库根级残留资源的清理计划(库根相对 POSIX 路径)。"""

    temp_files: tuple[str, ...]
    staging_files: tuple[str, ...]
    staging_dirs: tuple[str, ...]
    freed_bytes: int

    @property
    def planned_files(self) -> int:
        """计划删除的文件总数。"""
        return len(self.temp_files) + len(self.staging_files)

    @property
    def dirs_count(self) -> int:
        """计划移除的目录总数。"""
        return len(self.staging_dirs)

    @property
    def has_work(self) -> bool:
        """计划是否包含任何可清理项。"""
        return bool(self.planned_files or self.dirs_count)


@dataclass(frozen=True)
class AppliedCleanup:
    """一次清理执行的实际结果。"""

    removed_files: int
    removed_dirs: int
    freed_bytes: int


class _DeleteTracker:
    """按 inode 链接数计算删除后实际释放的字节数。"""

    def __init__(self) -> None:
        self._inodes: dict[tuple[int, int], list[int]] = {}

    def note(self, info: os.stat_result) -> None:
        """记录一个已删除文件的大小、链接数与出现次数。"""
        key = (int(info.st_dev), int(info.st_ino))
        record = self._inodes.setdefault(
            key, [int(info.st_size), int(info.st_nlink), 0]
        )
        record[2] += 1

    def freed_bytes(self) -> int:
        """返回删除后真正释放的字节数。"""
        return sum(
            record[0] for record in self._inodes.values() if record[1] <= record[2]
        )


def _stat_is_link(info: os.stat_result) -> bool:
    """判断 stat 结果是否表示符号链接或 Windows 重解析点。"""
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(_FILE_ATTRIBUTE_REPARSE_POINT and attributes & _FILE_ATTRIBUTE_REPARSE_POINT)


def _lstat_or_none(path: Path) -> os.stat_result | None:
    """读取路径自身(不跟随链接)的 stat;不存在返回 ``None``。"""
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def _lexists(path: Path) -> bool:
    """判断目录项是否存在,包括断开的符号链接。"""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _validate_game_id(game: str) -> str:
    """校验游戏 ID 是安全的单段目录名。"""
    if not isinstance(game, str) or not game:
        raise CleanupError("游戏 ID 必须是非空字符串")
    try:
        safe = normalize_relative(game)
    except (TypeError, ValueError) as exc:
        raise CleanupError(f"游戏 ID 不安全: {game!r}") from exc
    if safe != game or "/" in safe or safe.startswith("."):
        raise CleanupError(f"游戏 ID 不安全: {game!r}")
    return safe


def is_temp_name(name: str) -> bool:
    """判断文件名是否匹配已知的写入临时文件命名模式。

    覆盖 ``core.fsutil`` 与迁移的 ``*.tmp``、写入器
    ``.<name>.<uuid>.part``、快照发布的 ``<name>.part-<uuid>``。
    """
    lowered = name.casefold()
    if lowered.endswith(".tmp"):
        return True
    if lowered.startswith(".") and lowered.endswith(".part"):
        return True
    return re.search(r"\.part-[0-9a-f]{32}\Z", name) is not None


def _relative_path_no_reparse(base: Path, relative: str) -> Path:
    """解析相对路径并拒绝现存路径组件为链接或重解析点。"""
    try:
        safe = normalize_relative(relative)
    except (TypeError, ValueError) as exc:
        raise CleanupError(f"路径不安全: {relative!r}") from exc
    cursor = base
    for part in safe.split("/"):
        cursor = cursor / part
        info = _lstat_or_none(cursor)
        if info is None:
            continue
        if _stat_is_link(info):
            raise CleanupError(f"路径不能经过符号链接或重解析点: {cursor}")
    return cursor


def _preview_freed_bytes(root: Path, relative_paths: list[str]) -> int:
    """按 inode 链接数预估删除这些文件后可释放的字节数。"""
    tracker = _DeleteTracker()
    for relative in relative_paths:
        try:
            path = _relative_path_no_reparse(root, relative)
        except OSError as exc:
            raise CleanupError(f"待清理文件路径无法读取: {relative} ({exc})") from exc
        try:
            info = os.lstat(path)
        except FileNotFoundError as exc:
            raise CleanupError(f"待清理文件不存在: {path}") from exc
        except OSError as exc:
            raise CleanupError(f"待清理文件无法读取: {path} ({exc})") from exc
        if _stat_is_link(info) or not stat.S_ISREG(info.st_mode):
            raise CleanupError(f"待清理目标不是普通文件: {path}")
        tracker.note(info)
    return tracker.freed_bytes()


def _scan_assets(tree_root: Path) -> tuple[
    dict[str, tuple[str, int]],
    list[str],
    list[tuple[str, str, int]],
]:
    """扫描 ``assets/`` 树,返回大小表、目录列表与疑似临时文件资产。

    Raises:
        CleanupError: 资产目录或条目是链接、重解析点、非普通文件或无法读取。
    """
    asset_root = tree_root / "assets"
    info = _lstat_or_none(asset_root)
    if info is None:
        return {}, [], []
    if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"资产路径不是普通目录: {asset_root}")
    files: dict[str, tuple[str, int]] = {}
    directories: list[str] = []
    temp_like: list[tuple[str, str, int]] = []
    stack: list[tuple[Path, str]] = [(asset_root, "assets")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise CleanupError(f"无法遍历资产目录: {directory} ({exc})") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise CleanupError(f"无法读取资产条目: {entry_path} ({exc})") from exc
            if _stat_is_link(entry_info):
                raise CleanupError(f"资产树含符号链接或重解析点，拒绝清理: {entry_path}")
            relative = f"{prefix}/{entry.name}"
            if stat.S_ISDIR(entry_info.st_mode):
                directories.append(relative)
                stack.append((entry_path, relative))
            elif stat.S_ISREG(entry_info.st_mode):
                key = size_table_key(relative)
                if key in files:
                    raise CleanupError(f"资产路径大小写冲突: {relative}")
                size = int(entry_info.st_size)
                files[key] = (relative, size)
                if is_temp_name(entry.name):
                    temp_like.append((key, relative, size))
            else:
                raise CleanupError(f"资产树含非普通文件条目: {entry_path}")
    directories.sort()
    return files, directories, temp_like


def _scan_index_files(
    game: str, index_dir: Path
) -> dict[str, tuple[str, int]]:
    """列出 ``<game>/index/gNNNN.json``,返回代际 id 到库根相对路径与大小。"""
    info = _lstat_or_none(index_dir)
    if info is None:
        return {}
    if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"索引路径不是普通目录: {index_dir}")
    found: dict[str, tuple[str, int]] = {}
    try:
        with os.scandir(index_dir) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name.casefold())
    except OSError as exc:
        raise CleanupError(f"无法遍历索引目录: {index_dir} ({exc})") from exc
    for entry in entries:
        match = _GENERATION_NAME.fullmatch(entry.name)
        if match is None:
            continue
        entry_path = Path(entry.path)
        try:
            entry_info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise CleanupError(f"无法读取索引文件: {entry_path} ({exc})") from exc
        if _stat_is_link(entry_info) or not stat.S_ISREG(entry_info.st_mode):
            raise CleanupError(f"索引条目不是普通文件: {entry_path}")
        found[match.group(1)] = (
            f"{game}/index/{entry.name}",
            int(entry_info.st_size),
        )
    return found


def _read_cleanup_index(
    root: Path, relative: str, game: str, generation: str
) -> GenerationIndex:
    """读取保留索引并核对磁盘身份,失败时拒绝清理。"""
    path = root / Path(*relative.split("/"))
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        index = GenerationIndex.from_dict(document)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError) as exc:
        raise CleanupError(f"保留索引无法读取或解析: {path} ({exc})") from exc
    if (index.game, index.generation) != (game, generation):
        raise CleanupError(
            f"保留索引身份与路径不一致: {path} 中是 {index.game}/{index.generation}"
        )
    return index


def _overlay_asset_references(tree_root: Path, game: str) -> set[str]:
    """读取 ``derived/view/overlay.json`` 引用的资产大小表键。"""
    overlay = tree_root / "derived" / "view" / "overlay.json"
    try:
        info = _lstat_or_none(overlay)
    except OSError as exc:
        raise CleanupError(f"增量观看清单路径无法读取，拒绝清理: {overlay} ({exc})") from exc
    if info is None:
        return set()
    if _stat_is_link(info) or not stat.S_ISREG(info.st_mode):
        raise CleanupError(f"增量观看清单不是普通文件: {overlay}")
    for parent in (tree_root / "derived", tree_root / "derived" / "view"):
        try:
            parent_info = _lstat_or_none(parent)
        except OSError as exc:
            raise CleanupError(
                f"增量观看清单路径无法读取，拒绝清理: {parent} ({exc})"
            ) from exc
        if parent_info is not None and (
            _stat_is_link(parent_info) or not stat.S_ISDIR(parent_info.st_mode)
        ):
            raise CleanupError(f"增量观看清单路径不安全: {parent}")
    try:
        document = json.loads(overlay.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise CleanupError(f"增量观看清单无法读取，拒绝清理: {overlay} ({exc})") from exc
    if (
        not isinstance(document, dict)
        or document.get("schema") != 1
        or document.get("game") != game
        or not isinstance(document.get("entries"), list)
    ):
        raise CleanupError(f"增量观看清单格式无效，拒绝清理: {overlay}")
    references: set[str] = set()
    for row in document["entries"]:
        if not isinstance(row, dict):
            raise CleanupError(f"增量观看清单条目无效，拒绝清理: {overlay}")
        files = row.get("files")
        if not isinstance(files, list):
            raise CleanupError(f"增量观看清单条目缺少文件表，拒绝清理: {overlay}")
        for item in files:
            if not isinstance(item, dict):
                raise CleanupError(f"增量观看清单文件条目无效，拒绝清理: {overlay}")
            path = item.get("path")
            if not isinstance(path, str) or not path:
                raise CleanupError(f"增量观看清单含无效文件路径，拒绝清理: {overlay}")
            try:
                relative = normalize_relative(path)
            except (TypeError, ValueError) as exc:
                raise CleanupError(f"增量观看清单含不安全路径: {path!r}") from exc
            if relative.startswith("assets/"):
                references.add(size_table_key(relative))
    return references


def _scan_temp_files(tree_root: Path, game: str) -> list[tuple[str, int]]:
    """在游戏树(不含 ``assets/`` 与 ``.next``)中查找已知临时文件。"""
    found: list[tuple[str, int]] = []
    stack: list[tuple[Path, str]] = [(tree_root, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise CleanupError(f"无法遍历游戏目录: {directory} ({exc})") from exc
        for entry in entries:
            if not prefix and entry.name in ("assets", NEXT_DIR):
                continue
            entry_path = Path(entry.path)
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise CleanupError(f"无法读取游戏目录条目: {entry_path} ({exc})") from exc
            if _stat_is_link(entry_info):
                continue
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            if stat.S_ISDIR(entry_info.st_mode):
                stack.append((entry_path, relative))
            elif stat.S_ISREG(entry_info.st_mode) and is_temp_name(entry.name):
                found.append((f"{game}/{relative}", int(entry_info.st_size)))
    found.sort(key=lambda item: item[0])
    return found


def _validate_staging_recovery(
    tree_root: Path,
    game: str,
    active: str,
    record: dict[str, Any],
    actual_files: dict[str, int],
) -> None:
    """校验与当前清单匹配的 ``.next`` 事务标记与暂存树,失败拒绝恢复。"""
    raw_files = record.get("files")
    if not isinstance(raw_files, dict):
        raise CleanupError("派生暂存事务标记文件表无效")
    raw_remove = record.get("remove", [])
    if not isinstance(raw_remove, list):
        raise CleanupError("派生暂存事务标记删除表无效")

    expected: dict[str, tuple[int, str]] = {}
    for raw_relative, metadata in raw_files.items():
        if not isinstance(raw_relative, str):
            raise CleanupError("派生暂存事务路径无效")
        try:
            relative = normalize_relative(raw_relative)
        except (TypeError, ValueError) as exc:
            raise CleanupError(f"派生暂存事务路径无效: {raw_relative!r}") from exc
        if relative != raw_relative:
            raise CleanupError(f"派生暂存事务路径未规范化: {raw_relative!r}")
        top = relative.split("/", 1)[0]
        if top in {"assets", "index", NEXT_DIR} or relative == ".transaction.json":
            raise CleanupError(f"派生暂存事务路径越界: {raw_relative!r}")
        if not isinstance(metadata, dict):
            raise CleanupError(f"派生暂存事务记录无效: {raw_relative!r}")
        size = metadata.get("bytes")
        digest = metadata.get("sha256")
        if (
            not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or not isinstance(digest, str)
            or _SHA256_HEX.fullmatch(digest) is None
        ):
            raise CleanupError(f"派生暂存文件元数据无效: {raw_relative!r}")
        expected[relative] = (size, digest)

    removal_paths: list[str] = []
    seen_removals: set[str] = set()
    for raw_relative in raw_remove:
        if not isinstance(raw_relative, str):
            raise CleanupError("派生暂存删除路径无效")
        try:
            relative = normalize_relative(raw_relative)
        except (TypeError, ValueError) as exc:
            raise CleanupError(f"派生暂存删除路径无效: {raw_relative!r}") from exc
        if relative != raw_relative or relative.split("/", 1)[0] not in {"derived", "view"}:
            raise CleanupError(f"派生暂存删除路径越界: {raw_relative!r}")
        if relative in seen_removals:
            raise CleanupError(f"派生暂存删除路径重复: {relative}")
        if relative in expected:
            raise CleanupError(f"派生暂存路径同时登记为写入与删除: {relative}")
        seen_removals.add(relative)
        removal_paths.append(relative)

    for relative, (size, _digest) in expected.items():
        source_size = actual_files.get(relative)
        target = _relative_path_no_reparse(tree_root, relative)
        target_info = _lstat_or_none(target)
        if target_info is not None and (
            _stat_is_link(target_info) or not stat.S_ISREG(target_info.st_mode)
        ):
            raise CleanupError(f"派生暂存目标不是普通文件: {relative}")
        if source_size is None:
            if target_info is None:
                raise CleanupError(f"派生暂存文件缺失: {relative}")
            if int(target_info.st_size) != size:
                raise CleanupError(f"派生暂存文件字节数不符: {relative}")
        elif source_size != size:
            raise CleanupError(f"派生暂存文件字节数不符: {relative}")

    for relative in removal_paths:
        target = _relative_path_no_reparse(tree_root, relative)
        target_info = _lstat_or_none(target)
        if target_info is not None and (
            _stat_is_link(target_info) or not stat.S_ISREG(target_info.st_mode)
        ):
            raise CleanupError(f"派生删除目标不是普通文件: {relative}")

    for relative in sorted(actual_files):
        if relative not in expected:
            raise CleanupError(f"派生暂存含未登记文件: {relative}")


def _plan_staging(
    tree_root: Path, game: str, active: str | None
) -> tuple[str, list[str], list[str]]:
    """规划游戏内 ``.next`` 的处理方式与文件/目录清单。"""
    next_rel = f"{game}/{NEXT_DIR}"
    next_dir = tree_root / NEXT_DIR
    info = _lstat_or_none(next_dir)
    if info is None:
        return "none", [], []
    if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"派生暂存路径不是普通目录: {next_dir}")
    files: list[str] = []
    dirs: list[str] = [next_rel]
    inner_files: dict[str, int] = {}
    stack: list[tuple[Path, str]] = [(next_dir, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise CleanupError(f"无法遍历派生暂存目录: {directory} ({exc})") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise CleanupError(f"无法读取派生暂存条目: {entry_path} ({exc})") from exc
            if _stat_is_link(entry_info):
                raise CleanupError(f"派生暂存含符号链接或重解析点，拒绝清理: {entry_path}")
            inner_relative = f"{prefix}/{entry.name}" if prefix else entry.name
            if stat.S_ISDIR(entry_info.st_mode):
                dirs.append(f"{next_rel}/{inner_relative}")
                stack.append((entry_path, inner_relative))
            elif stat.S_ISREG(entry_info.st_mode):
                inner_files[inner_relative] = int(entry_info.st_size)
                files.append(f"{next_rel}/{inner_relative}")
            else:
                raise CleanupError(f"派生暂存含非普通文件条目: {entry_path}")
    marker = next_dir / ".transaction.json"
    marker_info = _lstat_or_none(marker)
    if marker_info is not None and (
        _stat_is_link(marker_info) or not stat.S_ISREG(marker_info.st_mode)
    ):
        raise CleanupError(f"派生暂存事务标记不是普通文件: {marker}")
    recover = False
    if active is not None and marker_info is not None:
        try:
            raw = marker.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise CleanupError(f"派生暂存事务标记无法读取: {marker} ({exc})") from exc
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if (
            isinstance(record, dict)
            and record.get("generation") == active
            and record.get("index") == f"{game}/index/{active}.json"
        ):
            payload_files = {
                relative: size
                for relative, size in inner_files.items()
                if relative != ".transaction.json"
            }
            _validate_staging_recovery(tree_root, game, active, record, payload_files)
            recover = True
    files.sort(key=str.casefold)
    dirs.sort(key=str.casefold)
    return ("recover" if recover else "delete"), files, dirs


def _current_manifest(root: Path) -> Manifest | None:
    """读取当前清单并把解析错误转换为清理错误。"""
    try:
        return read_manifest(root)
    except (OSError, ValueError, TypeError, IncompatibleLibrary) as exc:
        raise CleanupError(f"资源库清单无法读取: {exc}") from exc


def discover_cleanup_games(library_root: str | os.PathLike[str]) -> list[str]:
    """列出清理扫描要覆盖的游戏 id:清单已登记游戏与候选孤儿目录。"""
    root = Path(library_root).resolve()
    current = _current_manifest(root)
    if current is None:
        return []
    installed: list[str] = []
    seen: set[str] = set()
    for row in current.games:
        if isinstance(row.id, str) and row.id not in seen:
            seen.add(row.id)
            installed.append(row.id)
    orphans: list[str] = []
    if root.is_dir():
        try:
            with os.scandir(root) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise CleanupError(f"无法读取资源库根目录: {root} ({exc})") from exc
        for entry in entries:
            name = entry.name
            if (
                name in seen
                or name in _RESERVED_TOP_LEVEL
                or name.startswith(".")
            ):
                continue
            entry_path = Path(entry.path)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise CleanupError(f"无法读取资源库条目: {entry_path} ({exc})") from exc
            if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
                continue
            if any(
                _lexists(entry_path / marker) for marker in _GAME_DIR_MARKERS
            ):
                orphans.append(name)
    return sorted([*installed, *orphans], key=str.casefold)


def plan_game_cleanup(
    library_root: str | os.PathLike[str], game: str
) -> GameCleanupPlan:
    """扫描单个游戏并生成清理计划;任何不确定状态都抛 ``CleanupError``。"""
    root = Path(library_root).resolve()
    safe_game = _validate_game_id(game)
    current = _current_manifest(root)
    if current is None:
        raise CleanupError("资源库缺少清单，无法判断要保留的索引")
    row = next((item for item in current.games if item.id == safe_game), None)
    if row is not None:
        kind = "installed"
        active = row.generation
        if not isinstance(active, str) or re.fullmatch(r"g\d+", active) is None:
            raise CleanupError(f"清单中的活动版本号无效: {active!r}")
        expected_index = f"{safe_game}/index/{active}.json"
        if row.path != safe_game or row.index != expected_index:
            raise CleanupError("当前清单不是受支持的活树版本化索引布局，拒绝清理")
        try:
            tree_root = active_game_root(root, safe_game, manifest=current)
        except (OSError, ValueError) as exc:
            raise CleanupError(f"活动游戏目录无法解析，拒绝清理: {exc}") from exc
        if tree_root != root / safe_game:
            raise CleanupError("活动游戏树与清单索引路径不一致，拒绝清理")
    else:
        kind = "orphan"
        active = None
        tree_root = root / safe_game
    tree_info = _lstat_or_none(tree_root)
    if tree_info is None or not stat.S_ISDIR(tree_info.st_mode):
        raise CleanupError(f"游戏目录不存在或不是目录: {tree_root}")
    if _stat_is_link(tree_info):
        raise CleanupError(f"游戏目录不能是符号链接或重解析点: {tree_root}")

    index_dir = tree_root / "index"
    index_files = _scan_index_files(safe_game, index_dir)
    if active is not None and active not in index_files:
        raise CleanupError(f"清单指向的活动索引不存在: {safe_game}/index/{active}.json")
    generations = sorted(index_files, key=lambda item: (int(item[1:]), item))
    if active is not None:
        active_number = int(active[1:])
        lower = [gen for gen in generations if gen != active and int(gen[1:]) < active_number]
        lower.sort(key=lambda item: (int(item[1:]), item))
        prior = lower[-CLEANUP_KEEP_INDEX:] if CLEANUP_KEEP_INDEX > 0 else []
        kept = sorted([active, *prior], key=lambda item: (int(item[1:]), item))
    else:
        kept = []
    kept_set = set(kept)
    remove_generations = [gen for gen in generations if gen not in kept_set]

    asset_sizes, asset_dirs, temp_like_assets = _scan_assets(tree_root)
    referenced_assets: set[str] = set()
    for generation in kept:
        index_relative = index_files[generation][0]
        index = _read_cleanup_index(root, index_relative, safe_game, generation)
        for entry in index.entries:
            for library_file in entry.files:
                try:
                    relative = normalize_relative(library_file.path)
                except (TypeError, ValueError) as exc:
                    raise CleanupError(
                        f"保留索引含不安全文件路径: {library_file.path!r}"
                    ) from exc
                if not relative.startswith("assets/"):
                    continue
                size = library_file.bytes
                if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                    raise CleanupError(f"保留索引中的资产大小无效: {relative}")
                key = size_table_key(relative)
                actual = asset_sizes.get(key)
                if actual is None or actual[1] != size:
                    raise CleanupError(
                        f"保留索引 {generation} 引用的资产缺失或大小不符: {relative}"
                    )
                referenced_assets.add(key)
    referenced_assets.update(_overlay_asset_references(tree_root, safe_game))

    temp_like_keys = {key for key, _relative, _size in temp_like_assets}
    asset_files: list[str] = []
    for key, (relative, _size) in asset_sizes.items():
        if key in referenced_assets:
            continue
        if key in temp_like_keys:
            continue
        asset_files.append(f"{safe_game}/{relative}")
    asset_files.sort(key=str.casefold)

    temp_files: list[str] = [
        f"{safe_game}/{relative}"
        for key, relative, _size in temp_like_assets
        if key not in referenced_assets
    ]
    non_asset_temp = _scan_temp_files(tree_root, safe_game)
    temp_files.extend(relative for relative, _size in non_asset_temp)
    temp_files = sorted(set(temp_files), key=str.casefold)

    kept_dir_keys: set[str] = set()
    for key in referenced_assets:
        actual = asset_sizes.get(key)
        if actual is None:
            continue
        parts = actual[0].split("/")[:-1]
        cursor = ""
        for part in parts:
            cursor = f"{cursor}/{part}" if cursor else part
            if cursor != "assets":
                kept_dir_keys.add(size_table_key(cursor))
    removable_asset_dirs = sorted(
        (
            f"{safe_game}/{directory}"
            for directory in asset_dirs
            if size_table_key(directory) not in kept_dir_keys
        ),
        key=str.casefold,
    )

    staging_mode, staging_files, staging_dirs = _plan_staging(
        tree_root, safe_game, active
    )
    recover_staging = staging_mode == "recover"

    delete_for_freed = [
        *(index_files[gen][0] for gen in remove_generations),
        *asset_files,
        *temp_files,
    ]
    if staging_mode == "delete":
        delete_for_freed.extend(staging_files)
    freed_bytes = _preview_freed_bytes(root, delete_for_freed)

    return GameCleanupPlan(
        game=safe_game,
        kind=kind,
        active=active,
        kept_indexes=tuple(kept),
        recover_staging=recover_staging,
        staging_mode=staging_mode,
        index_files=tuple(index_files[gen][0] for gen in remove_generations),
        asset_files=tuple(asset_files),
        temp_files=tuple(temp_files),
        staging_files=tuple(staging_files),
        staging_dirs=tuple(staging_dirs),
        asset_dirs=tuple(removable_asset_dirs),
        freed_bytes=freed_bytes,
    )


def _scan_staging_directory(
    root: Path, staging_dir: Path
) -> tuple[list[str], list[str]]:
    """扫描库根 ``.staging`` 的完整内容,返回库根相对文件与目录列表。"""
    info = _lstat_or_none(staging_dir)
    if info is None:
        return [], []
    if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"库暂存路径不是普通目录: {staging_dir}")
    files: list[str] = []
    dirs: list[str] = [STAGING_DIR]
    stack: list[tuple[Path, str]] = [(staging_dir, STAGING_DIR)]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise CleanupError(f"无法遍历库暂存目录: {directory} ({exc})") from exc
        for entry in entries:
            entry_path = Path(entry.path)
            try:
                entry_info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise CleanupError(f"无法读取库暂存条目: {entry_path} ({exc})") from exc
            if _stat_is_link(entry_info):
                raise CleanupError(f"库暂存含符号链接或重解析点，拒绝清理: {entry_path}")
            relative = f"{prefix}/{entry.name}"
            if stat.S_ISDIR(entry_info.st_mode):
                dirs.append(relative)
                stack.append((entry_path, relative))
            elif stat.S_ISREG(entry_info.st_mode):
                files.append(relative)
            else:
                raise CleanupError(f"库暂存含非普通文件条目: {entry_path}")
    files.sort(key=str.casefold)
    dirs.sort(key=str.casefold)
    return files, dirs


def plan_library_cleanup(library_root: str | os.PathLike[str]) -> LibraryCleanupPlan:
    """规划库根级残留(根目录临时文件与 ``.staging``)清理。"""
    root = Path(library_root).resolve()
    if not root.is_dir():
        return LibraryCleanupPlan((), (), (), 0)
    staging_files, staging_dirs = _scan_staging_directory(root, root / STAGING_DIR)
    root_temp: list[str] = []
    try:
        with os.scandir(root) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name.casefold())
    except OSError as exc:
        raise CleanupError(f"无法读取资源库根目录: {root} ({exc})") from exc
    for entry in entries:
        if entry.name == STAGING_DIR:
            continue
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError as exc:
            raise CleanupError(f"无法读取资源库根条目: {entry.path} ({exc})") from exc
        if _stat_is_link(info) or not stat.S_ISREG(info.st_mode):
            continue
        if is_temp_name(entry.name):
            root_temp.append(entry.name)
    root_temp.sort(key=str.casefold)
    freed_bytes = _preview_freed_bytes(
        root, [*root_temp, *staging_files]
    )
    return LibraryCleanupPlan(
        temp_files=tuple(root_temp),
        staging_files=tuple(staging_files),
        staging_dirs=tuple(staging_dirs),
        freed_bytes=freed_bytes,
    )


def _unlink_planned(root: Path, relative: str, tracker: _DeleteTracker) -> bool:
    """安全删除计划中的单个普通文件;文件已消失返回 ``False``。"""
    path = _relative_path_no_reparse(root, relative)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if _stat_is_link(info) or not stat.S_ISREG(info.st_mode):
        raise CleanupError(f"清理目标不是普通文件: {path}")
    try:
        os.unlink(path)
    except OSError as exc:
        raise CleanupError(f"无法删除文件: {path} ({exc})") from exc
    tracker.note(info)
    return True


def _rmdir_planned(root: Path, relative: str) -> bool:
    """安全删除计划中的空目录;目录已消失返回 ``False``。"""
    path = _relative_path_no_reparse(root, relative)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if _stat_is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CleanupError(f"清理目录目标不是普通目录: {path}")
    try:
        os.rmdir(path)
    except OSError as exc:
        raise CleanupError(f"无法删除目录: {path} ({exc})") from exc
    return True


def _dir_depth(relative: str) -> int:
    """返回相对路径的目录深度,用于从深到浅删除空目录。"""
    return relative.count("/")


def _touch_directory(path: Path) -> None:
    """尽力刷新目录时间戳,失败不阻断已完成的删除。"""
    with contextlib.suppress(OSError):
        if path.is_dir():
            os.utime(path, None)


def apply_game_cleanup(
    library_root: str | os.PathLike[str], plan: GameCleanupPlan
) -> AppliedCleanup:
    """在调用方已持有该游戏写锁的前提下执行清理计划。"""
    if not isinstance(plan, GameCleanupPlan):
        raise TypeError("apply_game_cleanup 需要 GameCleanupPlan")
    root = Path(library_root).resolve()
    safe_game = _validate_game_id(plan.game)
    tracker = _DeleteTracker()
    removed_files = 0
    removed_dirs = 0
    try:
        if plan.staging_mode == "recover":
            if plan.kind != "installed" or plan.active is None:
                raise CleanupError("只有已登记游戏的当前清单可以恢复派生暂存")
            try:
                GenerationWriter(root, safe_game, plan.active)
            except (OSError, ValueError, RuntimeError) as exc:
                raise CleanupError(f"派生暂存恢复失败: {exc}") from exc
            if _lexists(root / safe_game / NEXT_DIR):
                raise CleanupError("派生暂存恢复后仍然存在")
            removed_files += len(plan.staging_files)
            removed_dirs += len(plan.staging_dirs)
        elif plan.staging_mode == "delete":
            for relative in plan.staging_files:
                if _unlink_planned(root, relative, tracker):
                    removed_files += 1
            for relative in sorted(plan.staging_dirs, key=_dir_depth, reverse=True):
                if _rmdir_planned(root, relative):
                    removed_dirs += 1
        elif plan.staging_mode != "none":
            raise CleanupError(f"未知的派生暂存处理方式: {plan.staging_mode!r}")

        for relative in plan.index_files:
            if _unlink_planned(root, relative, tracker):
                removed_files += 1
        for relative in plan.asset_files:
            if _unlink_planned(root, relative, tracker):
                removed_files += 1
        for relative in plan.temp_files:
            if _unlink_planned(root, relative, tracker):
                removed_files += 1
        for relative in sorted(plan.asset_dirs, key=_dir_depth, reverse=True):
            if _rmdir_planned(root, relative):
                removed_dirs += 1
        if removed_files or removed_dirs:
            _touch_directory(root / safe_game)
    except CleanupError as exc:
        if isinstance(exc, CleanupApplyError):
            raise
        raise CleanupApplyError(
            str(exc),
            removed_files=removed_files,
            removed_dirs=removed_dirs,
            freed_bytes=tracker.freed_bytes(),
        ) from exc
    except OSError as exc:
        raise CleanupApplyError(
            f"清理失败: {exc}",
            removed_files=removed_files,
            removed_dirs=removed_dirs,
            freed_bytes=tracker.freed_bytes(),
        ) from exc
    return AppliedCleanup(
        removed_files=removed_files,
        removed_dirs=removed_dirs,
        freed_bytes=tracker.freed_bytes(),
    )


def apply_library_cleanup(
    library_root: str | os.PathLike[str], plan: LibraryCleanupPlan
) -> AppliedCleanup:
    """执行库根级残留清理计划。"""
    if not isinstance(plan, LibraryCleanupPlan):
        raise TypeError("apply_library_cleanup 需要 LibraryCleanupPlan")
    root = Path(library_root).resolve()
    tracker = _DeleteTracker()
    removed_files = 0
    removed_dirs = 0
    try:
        for relative in plan.temp_files:
            if _unlink_planned(root, relative, tracker):
                removed_files += 1
        for relative in plan.staging_files:
            if _unlink_planned(root, relative, tracker):
                removed_files += 1
        for relative in sorted(plan.staging_dirs, key=_dir_depth, reverse=True):
            if _rmdir_planned(root, relative):
                removed_dirs += 1
        if removed_files or removed_dirs:
            _touch_directory(root)
    except CleanupError as exc:
        if isinstance(exc, CleanupApplyError):
            raise
        raise CleanupApplyError(
            str(exc),
            removed_files=removed_files,
            removed_dirs=removed_dirs,
            freed_bytes=tracker.freed_bytes(),
        ) from exc
    except OSError as exc:
        raise CleanupApplyError(
            f"清理失败: {exc}",
            removed_files=removed_files,
            removed_dirs=removed_dirs,
            freed_bytes=tracker.freed_bytes(),
        ) from exc
    return AppliedCleanup(
        removed_files=removed_files,
        removed_dirs=removed_dirs,
        freed_bytes=tracker.freed_bytes(),
    )


__all__ = [
    "CLEANUP_KEEP_INDEX",
    "NEXT_DIR",
    "AppliedCleanup",
    "CleanupApplyError",
    "CleanupError",
    "GameCleanupPlan",
    "LibraryCleanupPlan",
    "apply_game_cleanup",
    "apply_library_cleanup",
    "discover_cleanup_games",
    "is_temp_name",
    "plan_game_cleanup",
    "plan_library_cleanup",
]
