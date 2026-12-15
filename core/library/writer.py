"""活树写入事务：资产与版本化索引直写，派生文件暂存后提交清单。"""

import codecs
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import shutil
import stat
import time
import uuid
from pathlib import Path
from typing import Any

from core.library import manifest, paths, schema, view_index
from core.library.layout import active_index_path
from core.library.manifest import GENERATIONS_DIR
from core.library.presentation import summarize_failures
from core.library.schema import GenerationIndex, IndexEntry, LibraryFile, SourceRef
from core.library.verify import VerifyReport

# 库根下的暂存目录名(与 `generations/` 同级;异常中断的遗留物由 sweep_staging 清理)。
STAGING_DIR = ".staging"

# 落盘时的临时后缀:先写 `<name>.part` 再 `os.replace`,避免留下半份文件。
PART_SUFFIX = ".part"

# 大索引按块编码写盘,避免在内存里同时留下字符串和整份 UTF-8 字节。
_INDEX_CHUNK = 1 << 20


def _write_hashed_text(path: Path, text: str) -> tuple[int, str]:
    """按 UTF-8 分块写入文本，同时记录字节数与 SHA-256。

    Args:
        path: 目标文件；调用方保证父目录存在且文件不存在。
        text: 待写入文本。

    Returns:
        tuple[int, str]: 实际写入的字节数与 SHA-256 十六进制摘要。
    """
    digest = hashlib.sha256()
    size = 0
    encoder = codecs.getincrementalencoder("utf-8")()
    with path.open("xb") as stream:
        for start in range(0, len(text), _INDEX_CHUNK):
            chunk = encoder.encode(text[start:start + _INDEX_CHUNK])
            if chunk:
                stream.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        tail = encoder.encode("", final=True)
        if tail:
            stream.write(tail)
            digest.update(tail)
            size += len(tail)
        stream.flush()
        os.fsync(stream.fileno())
    return size, digest.hexdigest()


def _publish_without_overwrite(part: Path, target: Path) -> None:
    """把同目录临时文件发布到目标路径，绝不覆盖已存在的目标。

    优先硬链接：同卷零拷贝，目标已存在时必然失败。exFAT/FAT32 与部分网络盘
    不支持硬链接（Windows 报 ``WinError 1 函数不正确``），此时退回同目录原子
    改名；改名之前再查一次目标，目标已出现就保留原错误，不覆盖不可变产物。

    Args:
        part: 已写完并 ``fsync`` 的临时文件。
        target: 目标路径，调用方已确认不存在。

    Raises:
        FileExistsError: 目标在发布过程中出现。
        OSError: 硬链接与改名都失败；临时文件由调用方清理。

    复杂度:
        时间 O(1)（硬链接成功）或同目录改名的开销；空间 O(1)。
    """
    try:
        os.link(part, target)
    except FileExistsError:
        raise
    except OSError:
        if target.exists():
            raise
        os.replace(part, target)
    else:
        part.unlink()


def _hash_file(path: Path) -> tuple[int, str]:
    """分块读取文件并计算字节数与 SHA-256。

    Args:
        path: 待读取文件。

    Returns:
        tuple[int, str]: 文件字节数与 SHA-256 十六进制摘要。
    """
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_INDEX_CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


class _DataclassEncoder(json.JSONEncoder):
    """按 dataclass 字段直接产出 JSON。

    ``GenerationIndex.to_dict`` 会先对整份索引做一次 ``dataclasses.asdict``
    深拷贝；二十三万条条目下这次拷贝约两秒。序列化时直接读取字段，JSON 编码器
    边读边写，产物与 ``to_dict`` 逐字段一致。
    """

    def default(self, value: object) -> object:
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {
                field.name: getattr(value, field.name)
                for field in dataclasses.fields(value)
            }
        return super().default(value)


class CollisionError(RuntimeError):
    """同路径内容冲突(同 ``sha8`` 桶同名但完整 SHA-256 不同,即前缀碰撞)。

    前缀碰撞意味着「分桶路径相同、内容不同」,继续写入会覆盖既有字节;此时
    **不改名、不覆盖**,直接中止本次事务。
    """


class GenerationWriter:
    """一次活树写入事务。

    Attributes:
        library_root: 库根目录。
        game: 游戏 id。
        generation: 目标代际 id。
        game_root: 游戏活树目录 ``<library_root>/<game>``。
        derived_staging: 本次派生文件暂存目录 ``<game_root>/.next``。
    """

    def __init__(self, library_root: str | Path, game: str, generation: str) -> None:
        """创建一次写入事务(不落盘;目录在首次写入时按需建立)。

        Args:
            library_root: 库根目录。
            game: 游戏 id。
            generation: 目标代际 id(建议由 ``manifest.generation_id_next`` 取得)。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        root = Path(library_root)
        safe_game = paths.normalize_relative(game)
        safe_generation = paths.normalize_relative(generation)
        if "/" in safe_game or "/" in safe_generation:
            raise ValueError("游戏 id 与版本标识必须是安全的单段路径")
        if not re.fullmatch(r"g\d+", safe_generation):
            raise ValueError(f"版本标识必须采用 gNNNN 形态: {generation!r}")
        self.library_root = root
        self.game = safe_game
        self.generation = safe_generation
        self.game_root = root / safe_game
        self.derived_staging = self.game_root / ".next"
        # 兼容旧模块的 generation_root 参数；现在它指向活树根，不再是独立暂存目录。
        self.staging_dir = self.game_root
        self.generation_dir = root / GENERATIONS_DIR / safe_game / safe_generation
        self._report: VerifyReport | None = None
        self._index: GenerationIndex | None = None
        self._committed = False
        self._written: set[str] = set()
        self._staged_derived: set[str] = set()
        self._staged_removals: set[str] = set()
        self._viewer_ext_file: LibraryFile | None = None
        self._known_files: dict[str, tuple[str, int]] | None = None
        self._written_digests: dict[str, tuple[str, int]] = {}
        self._staged_records: dict[str, dict[str, Any]] | None = None
        self._index_payload: tuple[int, str] | None = None
        self._game_files: dict[str, int] | None = None
        self.dedup_linked = 0
        self.dedup_fallback: list[str] = []
        if self.game_root.is_symlink():
            raise ValueError(f"游戏活树根不能是符号链接: {self.game_root}")
        self._assert_within(self.library_root, self.game_root)
        self._recover_derived_staging()

    @staticmethod
    def _assert_within(root: Path, candidate: Path) -> None:
        """拒绝符号链接把写入路径带出指定根目录。"""
        resolved_root = root.resolve()
        resolved_candidate = candidate.resolve()
        try:
            resolved_candidate.relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError(f"写入路径越出资源库目录: {candidate}") from exc

    @staticmethod
    def _assert_no_symlink_components(root: Path, candidate: Path) -> None:
        """拒绝写路径的现存组成部分通过符号链接改写目标位置。"""
        try:
            relative = candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"写入路径不在预期目录内: {candidate}") from exc
        cursor = root
        if cursor.is_symlink():
            raise ValueError(f"写入根目录不能是符号链接: {cursor}")
        for part in relative.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError(f"写入路径不能经过符号链接: {cursor}")

    def _target_path(self, relative: str) -> Path:
        """解析并校验相对游戏根的写入路径。"""
        safe_relative = paths.normalize_relative(relative)
        target = self.game_root.joinpath(*safe_relative.split("/"))
        self._assert_no_symlink_components(self.game_root, target)
        self._assert_within(self.game_root, target)
        return target

    def _next_path(self, relative: str) -> Path:
        """解析派生暂存路径，并阻止它覆盖资产桶或版本化索引。"""
        safe_relative = paths.normalize_relative(relative)
        if safe_relative.split("/", 1)[0] in {"assets", "index", ".next"} or safe_relative == ".transaction.json":
            raise paths.UnsafePath("派生暂存不能写入 assets/ 或 index/ 路径")
        target = self.derived_staging.joinpath(*safe_relative.split("/"))
        self._assert_no_symlink_components(self.derived_staging, target)
        self._assert_within(self.derived_staging, target)
        return target

    def _recover_derived_staging(self) -> None:
        """按清单指针恢复已提交的 .next，或清掉未提交的残留。"""
        if not self.derived_staging.exists():
            return
        if self.derived_staging.is_symlink():
            raise RuntimeError(f"派生暂存目录不能是符号链接: {self.derived_staging}")
        marker = self.derived_staging / ".transaction.json"
        if marker.is_symlink():
            raise RuntimeError(f"派生暂存事务标记不能是符号链接: {marker}")
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise RuntimeError(f"派生暂存缺少事务标记: {self.derived_staging}") from exc
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(f"派生暂存事务标记无法读取: {marker}") from exc
        if not isinstance(record, dict):
            raise RuntimeError(f"派生暂存事务标记格式无效: {marker}")
        current = manifest.read_manifest(self.library_root)
        active = next((item for item in (current.games if current else []) if item.id == self.game), None)
        if active is not None and (
            active.generation == record.get("generation")
            and active.index == record.get("index")
        ):
            self._materialize_staged_tree()
            return
        self._remove_derived_staging()

    def _materialize_staged_tree(self) -> int:
        """将 `.next` 中的派生文件逐个原子替换到游戏活树。

        Returns:
            int: 成功落位的派生文件数。

        Raises:
            RuntimeError: 暂存树或其中的条目包含符号链接，或提交指针不匹配。
            OSError: 目录创建、文件替换或清理失败。

        复杂度:
            时间 O(派生文件数 + 文件字节数的元数据操作)，空间 O(文件数)。
        """
        if not self.derived_staging.exists():
            return 0
        if self.derived_staging.is_symlink():
            raise RuntimeError(f"派生暂存目录不能是符号链接: {self.derived_staging}")
        marker = self.derived_staging / ".transaction.json"
        if marker.is_symlink() or not marker.is_file():
            raise RuntimeError(f"派生暂存事务标记缺失或不安全: {marker}")
        record = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise RuntimeError(f"派生暂存事务标记格式无效: {marker}")
        staged_generation = record.get("generation")
        if (
            not isinstance(staged_generation, str)
            or not re.fullmatch(r"g\d+", staged_generation)
            or record.get("index") != f"{self.game}/index/{staged_generation}.json"
            or not isinstance(record.get("files"), dict)
            or not isinstance(record.get("remove", []), list)
        ):
            raise RuntimeError(f"派生暂存事务标记身份无效: {marker}")
        removal_paths: list[tuple[str, Path]] = []
        removal_relatives: set[str] = set()
        for raw_relative in record.get("remove", []):
            relative = self._validate_removal_path(raw_relative)
            if relative in removal_relatives:
                raise RuntimeError(f"派生删除路径重复: {relative}")
            removal_relatives.add(relative)
            target = self._target_path(relative)
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise RuntimeError(f"派生删除目标不是普通文件: {target}")
            removal_paths.append((relative, target))
        current = manifest.read_manifest(self.library_root)
        active = next((item for item in (current.games if current else []) if item.id == self.game), None)
        if (
            active is None
            or active.generation != staged_generation
            or active.index != record["index"]
        ):
            raise RuntimeError("派生文件只能在清单提交后物化")

        staged_files: list[tuple[Path, Path, str, int, str]] = []
        expected_paths: set[str] = set()
        for raw_relative, metadata in record["files"].items():
            try:
                relative = paths.normalize_relative(raw_relative)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"派生暂存事务路径无效: {raw_relative!r}") from exc
            if relative != raw_relative or not isinstance(metadata, dict):
                raise RuntimeError(f"派生暂存事务记录无效: {raw_relative!r}")
            size = metadata.get("bytes")
            digest = metadata.get("sha256")
            if (
                not isinstance(size, int)
                or isinstance(size, bool)
                or size < 0
                or not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)
            ):
                raise RuntimeError(f"派生暂存文件元数据无效: {raw_relative!r}")
            source = self._next_path(relative)
            target = self._target_path(relative)
            expected_paths.add(relative)
            staged_files.append((source, target, relative, size, digest))

        for relative, _target in removal_paths:
            if relative in expected_paths:
                raise RuntimeError(f"派生暂存路径同时登记为写入与删除: {relative}")

        actual_paths: set[str] = set()
        for source in sorted(self.derived_staging.rglob("*")):
            if source.is_symlink():
                raise RuntimeError(f"派生暂存文件不能是符号链接: {source}")
            if not source.is_file() or source == marker:
                continue
            relative = source.relative_to(self.derived_staging).as_posix()
            actual_paths.add(relative)
        if not actual_paths.issubset(expected_paths):
            unexpected = sorted(actual_paths - expected_paths)
            raise RuntimeError(f"派生暂存含未登记文件: {unexpected[:5]}")

        moved = 0
        for source, target, relative, expected_size, expected_digest in staged_files:
            target.parent.mkdir(parents=True, exist_ok=True)
            self._assert_no_symlink_components(self.game_root, target)
            self._assert_within(self.game_root, target.parent)
            if source.exists():
                if source.is_symlink() or not source.is_file():
                    raise RuntimeError(f"派生暂存目标不是普通文件: {source}")
                if source.stat().st_size != expected_size:
                    raise RuntimeError(f"派生暂存字节数不符: {relative}")
                os.replace(source, target)
                moved += 1
            elif not self._file_matches(target, expected_size, expected_digest):
                raise RuntimeError(f"派生文件缺失或物化结果不符: {relative}")
        for _relative, target in removal_paths:
            if target.exists():
                target.unlink()
        self._remove_derived_staging()
        self._touch_game_root()
        return moved

    @staticmethod
    def _file_matches(path: Path, size: int, digest: str) -> bool:
        """检查恢复时已物化的文件身份，避免把缺失暂存误判为完成。"""
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == digest

    def _touch_game_root(self) -> None:
        """更新活树根目录时间戳，供按目录 mtime 缓存的占用统计失效。"""
        if self.game_root.is_dir():
            os.utime(self.game_root, None)

    def _remove_derived_staging(self) -> None:
        """移除游戏内派生暂存，不触碰活树资产与索引。"""
        if self.derived_staging.is_symlink():
            raise RuntimeError(f"拒绝递归删除符号链接暂存目录: {self.derived_staging}")
        if self.derived_staging.exists():
            shutil.rmtree(self.derived_staging)

    def _load_known_files(self) -> dict[str, tuple[str, int]]:
        """从当前索引读取路径、摘要和大小元数据，不读取资产字节。"""
        if self._known_files is not None:
            return self._known_files
        known: dict[str, tuple[str, int]] = {}
        try:
            index_path = active_index_path(self.library_root, self.game)
            document = GenerationIndex.from_dict(
                json.loads(index_path.read_text(encoding="utf-8"))
            )
            for entry in document.entries:
                for file in entry.files:
                    relpath = paths.normalize_relative(file.path)
                    value = (file.sha256, file.bytes)
                    if relpath in known and known[relpath] != value:
                        raise ValueError(f"当前索引对同一路径记录了冲突元数据: {relpath}")
                    known[relpath] = value
        except FileNotFoundError:
            pass
        self._known_files = known
        return known

    def register_existing_index(self, index: GenerationIndex) -> None:
        """登记旧索引中的文件元数据，不读取资产字节。

        调用方通常刚解析过活动索引；这里直接以传入的索引建表，不再从磁盘重读
        并重解析一份二十三万条的索引。已有登记表只做合并。

        Args:
            index: 已通过快速完整性校验的旧索引。

        Returns:
            None.

        Raises:
            ValueError: 索引属于其他游戏或同一路径元数据冲突。
        """
        if index.game != self.game or not re.fullmatch(r"g\d+", index.generation):
            raise ValueError("旧索引身份与 writer 游戏不一致")
        known = self._known_files
        if known is None:
            known = {}
            self._known_files = known
        for entry in index.entries:
            for library_file in entry.files:
                relative = paths.normalize_relative(library_file.path)
                value = (library_file.sha256, library_file.bytes)
                previous = known.get(relative)
                if previous is not None and previous != value:
                    raise ValueError(f"合并索引对同一路径记录了冲突元数据: {relative}")
                known[relative] = value

    def _reuse_or_reject_existing(
        self, relpath: str, target: Path, digest: str, size: int
    ) -> bool:
        """仅在摘要与大小可证相同时复用既有文件，否则拒绝覆盖。"""
        expected = self._written_digests.get(relpath)
        if expected is None:
            expected = self._load_known_files().get(relpath)
        if expected is not None:
            if expected == (digest, size) and target.stat().st_size == size:
                self._written_digests[relpath] = expected
                self._written.add(relpath)
                self.dedup_linked += 1
                return True
            raise CollisionError(f"目标路径已存在但索引摘要或大小不同: {target}")
        existing_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing_digest != digest or target.stat().st_size != size:
            raise CollisionError(
                f"目标路径已存在且内容不同(已存 sha256={existing_digest},新内容 sha256={digest}): {target}"
            )
        self._written_digests[relpath] = (digest, size)
        self._written.add(relpath)
        self.dedup_linked += 1
        return True

    def _write_asset(self, target: Path, data: bytes) -> None:
        """把新文件写入同目录唯一临时文件，再以不覆盖方式落位。"""
        target.parent.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlink_components(self.game_root, target)
        self._assert_within(self.game_root, target)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}{PART_SUFFIX}")
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            _publish_without_overwrite(temporary, target)
            self._touch_game_root()
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise

    def _replace_asset(self, target: Path, data: bytes) -> None:
        """原子替换既有固定路径文件，供观看层派生文档原地刷新。

        固定路径的普通资产仍然禁止覆盖（:meth:`add_raw` 默认行为）；只有调用方
        显式声明 ``replace=True`` 时才走这里。派生文档按稳定路径被目录与剧情
        程序引用，原地替换能让所有引用同时拿到新内容。

        Args:
            target: 已存在的目标文件。
            data: 完整新字节。

        Raises:
            OSError: 写入或替换失败；临时文件会被清理后重抛。

        复杂度:
            时间 O(len(data))，空间 O(len(data))。
        """
        target.parent.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlink_components(self.game_root, target)
        self._assert_within(self.game_root, target)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}{PART_SUFFIX}")
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            self._touch_game_root()
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise

    def add_file(self, kind: str, role: str, original_name: str, data: bytes) -> LibraryFile:
        """把内容寻址文件直接写入游戏活树并返回索引记录。

        路径由 :func:`core.library.paths.asset_relpath` 组装。既有索引能证明摘要与
        大小相同时直接复用，不读资产字节；未被索引记录的目标则计算磁盘摘要，避免
        ``sha8`` 前缀碰撞覆盖旧文件。

        Args:
            kind: 资源类别,必须属于 :data:`core.library.schema.KINDS`。
            role: 文件角色(texture / atlas / skel / audio / text 等)。
            original_name: 原文件名(单个文件名,落盘名恒为它)。
            data: 文件字节。

        Returns:
            LibraryFile: ``path`` 相对游戏根，``role`` 原样，包含新内容的大小与摘要。

        Raises:
            CollisionError: 目标路径已存在且内容不同(完整 SHA-256 不同)。
            core.library.paths.UnsafePath: ``kind`` 非法、``original_name`` 不是合法单个文件名。
            OSError: 写入失败(临时文件会被清理后重抛)。

        复杂度:
            时间 O(len(data))；未知既有文件时再加其大小的摘要计算，空间 O(len(data))。
        """
        digest = hashlib.sha256(data).hexdigest()
        relpath = paths.asset_relpath(kind, digest, original_name)
        target = self._target_path(relpath)
        if target.exists():
            self._reuse_or_reject_existing(relpath, target, digest, len(data))
            return LibraryFile(relpath, role, len(data), digest)
        self._write_asset(target, data)
        self._written.add(relpath)
        self._written_digests[relpath] = (digest, len(data))
        self._report = None
        return LibraryFile(relpath, role, len(data), digest)

    def add_raw(
        self, relpath: str, data: bytes, role: str, *, replace: bool = False
    ) -> LibraryFile:
        """按给定相对路径原子写入数据并记账，不改变调用方指定的角色。

        ``add_raw`` 仍写入固定的游戏根相对路径。内容寻址资源应使用
        :meth:`add_file`；固定路径默认只允许摘要与大小完全一致的幂等复用。
        观看层派生文档这类被固定路径引用的文件，内容变完整时需要原地刷新，
        调用方可显式传 ``replace=True``，由 :meth:`_replace_asset` 原子替换。

        Args:
            relpath: 相对游戏根的路径，允许嵌套目录，反斜杠会规范化。
            data: 完整文件字节，允许空内容。
            role: 原样保留的文件角色。
            replace: 目标已存在且内容不同时是否原地替换；默认拒绝覆盖。

        Returns:
            LibraryFile: 规范化路径及本次实测的字节数、SHA-256。

        Raises:
            paths.UnsafePath: 相对路径非法。
            CollisionError: 目标已存在、内容不同且没有声明 ``replace``。
            OSError: 写入失败；清理临时文件后重抛。

        复杂度:
            时间 O(len(relpath) + len(data))，空间 O(len(relpath))。
        """
        relpath = paths.normalize_relative(relpath)
        digest = hashlib.sha256(data).hexdigest()
        target = self._target_path(relpath)
        self._report = None
        if target.exists():
            if replace:
                self._replace_asset(target, data)
            else:
                self._reuse_or_reject_existing(relpath, target, digest, len(data))
                return LibraryFile(relpath, role, len(data), digest)
        else:
            self._write_asset(target, data)
        self._written.add(relpath)
        self._written_digests[relpath] = (digest, len(data))
        return LibraryFile(relpath, role, len(data), digest)

    def dedup_stats(self) -> dict:
        """本次事务复用既有文件的账目。

        活树里资产路径就是内容寻址路径，同路径同摘要的目标直接跳过，不再另写
        副本。``linked`` 记复用次数，``fallback`` 只在调用方显式登记时出现。

        Returns:
            dict: ``{"linked": 复用数, "fallback": [回退复制的相对路径]}``。

        复杂度:
            时间/空间 O(回退数)。
        """
        return {"linked": self.dedup_linked, "fallback": sorted(self.dedup_fallback)}

    def add_viewer_ext(self, name: str, data: bytes) -> LibraryFile:
        """写入一个仅含数据的观看扩展，并记住最近一次扩展供合成索引。

        Args:
            name: 单个合法扩展文件名。
            data: 扩展文档的完整字节。

        Returns:
            LibraryFile: ``viewer-ext/<name>`` 文件，角色固定为 ``text``。

        Raises:
            paths.UnsafePath: 文件名非法。
            OSError: 写入失败。

        复杂度:
            时间 O(len(name) + len(data))，空间 O(len(name))。
        """
        file = self.stage_derived(paths.viewer_ext_relpath(name), data, "text")
        self._viewer_ext_file = file
        return file

    def add_native_ui(
        self, name: str, document: bytes, assets: list[tuple[str, bytes, str]] | None = None
    ) -> IndexEntry:
        """写入一份原生 UI 规格(主文档 + 图集)并返回其合成索引条目。

        主文档落在 ``native-ui/<name>.json``(角色 ``text``),图集落在
        ``native-ui/<name>/<asset>``。图集与文档同属一个派生条目:观看层只按这条
        条目取文件,不允许直接从资源桶借道。

        Args:
            name: 规格名(单个文件名形式的字符串,如 ``tskx``)。
            document: 规格文档的完整 UTF-8 字节。
            assets: 依次为 ``(文件名, 字节, 角色)``;角色如 ``texture``,可省略。

        Returns:
            IndexEntry: 键为主文档路径、带 ``native-ui`` 标签的派生条目。

        Raises:
            core.library.paths.UnsafePath: 名字或图集文件名非法。
            OSError: 写入失败。

        复杂度:
            时间 O(文档字节 + 图集字节),空间 O(文件数)。
        """
        document_file = self.stage_derived(paths.native_ui_relpath(name), document, "text")
        files = [document_file]
        for asset_name, data, role in assets or []:
            files.append(self.stage_derived(paths.native_ui_relpath(name, asset_name), data, role))
        return IndexEntry(
            key=document_file.path,
            kind="other",
            group="native-ui",
            tags=["native-ui"],
            files=files,
            source_bundles=[],
            depends_on=[],
            complete=True,
            ext={},
        )

    def viewer_ext_entry(self) -> IndexEntry:
        """为最近一次 ``add_viewer_ext`` 产物生成合成索引条目。

        Args:
            None

        Returns:
            IndexEntry: 已完成、无依赖、带 ``viewer-ext`` 标签的 ``other`` 条目。

        Raises:
            RuntimeError: 本事务尚未通过 ``add_viewer_ext`` 写入扩展。

        复杂度:
            时间空间 O(1)。
        """
        if self._viewer_ext_file is None:
            raise RuntimeError("尚未写入观看扩展，无法合成索引条目")
        return IndexEntry(
            key=self._viewer_ext_file.path,
            kind="other",
            group="viewer-ext",
            tags=["viewer-ext"],
            files=[self._viewer_ext_file],
            source_bundles=[],
            depends_on=[],
            complete=True,
            ext={},
        )

    def write_index(self, source: SourceRef, entries: list[IndexEntry]) -> GenerationIndex:
        """原子写入只读版本化索引文件。

        Args:
            source: 代际源身份(``asset_version`` / ``catalog_hash``)。
            entries: 该代际的全部资源条目。

        Returns:
            GenerationIndex: 与落盘内容一致的内存对象(可直接传给 :meth:`commit`)。

        Raises:
            FileExistsError: 目标版本已被当前指针引用，或目标编号不是可重试的孤儿编号。
            OSError: 游戏目录创建或写入失败。

        复杂度:
            时间 O(index 大小),空间同阶。
        """
        index = GenerationIndex(schema.SCHEMA, self.game, self.generation, source, entries)
        index_relative = f"index/{self.generation}.json"
        target = self._target_path(index_relative)
        payload = json.dumps(index, ensure_ascii=False, indent=2, cls=_DataclassEncoder) + "\n"
        if target.exists():
            try:
                existing = GenerationIndex.from_dict(
                    json.loads(target.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, KeyError, TypeError):
                existing = None
            if existing == index:
                self._index = index
                self._index_payload = _hash_file(target)
                self._report = None
                return index
            raise FileExistsError(f"版本化索引已存在且内容不同，禁止覆盖不可变索引: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlink_components(self.game_root, target)
        self._assert_within(self.game_root, target)
        part = target.with_name(f".{target.name}.{uuid.uuid4().hex}{PART_SUFFIX}")
        try:
            self._index_payload = _write_hashed_text(part, payload)
            _publish_without_overwrite(part, target)
        except BaseException:
            with contextlib.suppress(OSError):
                part.unlink(missing_ok=True)
            raise
        self._index = index
        self._report = None
        self._touch_game_root()
        return index

    def _read_next_marker(self) -> dict[str, Any]:
        """读取并校验当前事务标记，不写盘。"""
        marker = self.derived_staging / ".transaction.json"
        if marker.is_symlink() or not marker.is_file():
            raise RuntimeError(f"派生暂存事务标记缺失或不安全: {marker}")
        try:
            record = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise RuntimeError(f"派生暂存事务标记无法读取: {marker}") from exc
        if (
            not isinstance(record, dict)
            or record.get("generation") != self.generation
            or record.get("index") != f"{self.game}/index/{self.generation}.json"
            or not isinstance(record.get("files"), dict)
            or not isinstance(record.get("remove", []), list)
        ):
            raise RuntimeError(".next 事务标记身份无效")
        for relative in record.get("remove", []):
            self._validate_removal_path(relative)
        if len(set(record.get("remove", []))) != len(record.get("remove", [])):
            raise RuntimeError(".next 事务标记含重复派生删除路径")
        if set(record.get("remove", [])).intersection(record["files"]):
            raise RuntimeError("派生暂存路径同时登记为写入与删除")
        return record

    @staticmethod
    def _validate_removal_path(relative: Any) -> str:
        """限制事务删除只作用于派生文档和观看分片。"""
        try:
            safe = paths.normalize_relative(relative)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"派生删除路径无效: {relative!r}") from exc
        if safe != relative or safe.split("/", 1)[0] not in {"derived", "view"}:
            raise RuntimeError(f"派生删除路径越界: {relative!r}")
        return safe

    def _ensure_next_marker(self) -> None:
        """建立本次派生暂存的事务标记；已有标记时把文件表载入内存。"""
        self._assert_within(self.game_root, self.derived_staging)
        if self.derived_staging.exists() and self.derived_staging.is_symlink():
            raise RuntimeError(f"派生暂存目录不能是符号链接: {self.derived_staging}")
        self.derived_staging.mkdir(parents=True, exist_ok=True)
        marker = self.derived_staging / ".transaction.json"
        if marker.is_symlink():
            raise RuntimeError(f"派生暂存事务标记不能是符号链接: {marker}")
        if marker.is_file():
            if self._staged_records is None:
                record = self._read_next_marker()
                self._staged_records = dict(record["files"])
                self._staged_removals = set(record.get("remove", []))
            return
        self._staged_records = {}
        self._flush_next_marker()

    def _flush_next_marker(self) -> None:
        """把内存里的派生文件表一次性写回事务标记。

        分片数量可达数千；每写一个派生文件就重写并 fsync 整份标记会造成
        平方级开销。文件表先留在内存，提交前调用本方法落盘一次即可：
        标记只在清单提交后用于恢复，提交前崩溃时 ``.next`` 会被整体清掉。
        """
        if self._staged_records is None or not self.derived_staging.exists():
            return
        marker = self.derived_staging / ".transaction.json"
        if marker.is_symlink():
            raise RuntimeError(f"派生暂存事务标记不能是符号链接: {marker}")
        record = {
            "generation": self.generation,
            "index": f"{self.game}/index/{self.generation}.json",
            "files": self._staged_records,
            "remove": sorted(self._staged_removals),
        }
        temporary = marker.with_name(f".{marker.name}.{uuid.uuid4().hex}{PART_SUFFIX}")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                json.dump(record, stream, ensure_ascii=False, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, marker)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise

    def _record_staged_file(self, relative: str, size: int, digest: str) -> None:
        """把已完成的派生文件登记到内存文件表；提交前统一落盘。"""
        if self._staged_records is None:
            self._ensure_next_marker()
        assert self._staged_records is not None
        self._staged_records[relative] = {"bytes": size, "sha256": digest}

    def stage_derived(
        self, relpath: str, data: bytes, role: str = "text"
    ) -> LibraryFile:
        """把派生文件写到 ``<game>/.next``，返回相对游戏根的索引记录。"""
        if not isinstance(data, bytes):
            raise TypeError("派生文件内容必须是 bytes")
        safe_relative = paths.normalize_relative(relpath)
        if safe_relative in self._staged_removals:
            raise ValueError(f"派生路径同时登记为写入与删除: {safe_relative}")
        target = self._next_path(safe_relative)
        self._ensure_next_marker()
        target.parent.mkdir(parents=True, exist_ok=True)
        self._assert_no_symlink_components(self.derived_staging, target)
        self._assert_within(self.derived_staging, target)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}{PART_SUFFIX}")
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            raise
        digest = hashlib.sha256(data).hexdigest()
        self._record_staged_file(safe_relative, len(data), digest)
        self._report = None
        self._written.add(safe_relative)
        self._staged_derived.add(safe_relative)
        self._written_digests[safe_relative] = (digest, len(data))
        return LibraryFile(safe_relative, role, len(data), digest)

    def remove_derived(self, paths_to_remove: list[str] | tuple[str, ...] | set[str]) -> None:
        """登记提交后删除的派生文档或观看分片。"""
        self._ensure_next_marker()
        for raw_relative in paths_to_remove:
            relative = self._validate_removal_path(raw_relative)
            if relative in self._staged_derived:
                raise ValueError(f"派生路径同时登记为写入与删除: {relative}")
            if relative in self._staged_removals:
                continue
            target = self._target_path(relative)
            if target.exists() and (target.is_symlink() or not target.is_file()):
                raise ValueError(f"派生删除目标不是安全的普通文件: {target}")
            self._staged_removals.add(relative)
        self._report = None

    def add_view_shards(self, index: GenerationIndex) -> list[LibraryFile]:
        """把观看层分片写入 ``.next`` 暂存（``view/<kind>.json`` 与 ``view/index.json``）。

        分片必须和索引一起发布:观看层靠分片清单里的 ``generation`` 判断这份
        分片还是不是当前代,两者分开落盘就会有"新索引配旧分片"的窗口。写入走
        :meth:`stage_derived`,因此分片在提交后随其它派生文件一起物化。

        Args:
            index: 刚落盘(或即将落盘)的代际索引;分片从它的 ``entries`` 派生。

        Returns:
            list[LibraryFile]: 写出的分片,分片清单在前;角色固定 ``text``。

        Raises:
            core.library.view_index.ViewIndexError: 条目结构不符或文件路径不安全。
            core.library.paths.UnsafePath: 相对路径非法。
            OSError: 写入失败。

        复杂度:
            时间 O(条目数 + 分片正文大小),空间 O(分片正文大小)。
        """
        shards = view_index.build_shards(
            index.entries,
            game=self.game,
            generation=self.generation,
            asset_version=index.source.asset_version,
        )
        return [
            self.stage_derived(relpath, payload, "text")
            for relpath, payload in view_index.encode_shards(shards)
        ]

    def drop_unreferenced(self) -> int:
        """保留旧接口；活树资产由提交后的索引级 GC 统一回收。

        Returns:
            int: 恒为 ``0``。提交前删除可能破坏旧索引仍引用的不可变资产。
        """
        return 0

    def _scan_game_files(self) -> dict[str, int]:
        """一次遍历活树，返回相对路径到字节数，并拒绝符号链接。

        派生暂存目录（``.next``）里的文件不在此表，由 ``verify_staging`` 按暂存
        口径单独核对。Windows 上索引路径的大小写不敏感，键统一折叠后再比较。

        Returns:
            dict[str, int]: 相对游戏根的文件路径到实际字节数。

        Raises:
            ValueError: 活树含符号链接或非普通文件条目。
            OSError: 目录无法遍历。
        """
        sizes: dict[str, int] = {}
        stack = [(os.fspath(self.game_root), "")]
        while stack:
            directory, prefix = stack.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        path = entry.path
                        if entry.is_symlink():
                            raise ValueError(f"活树包含符号链接: {path}")
                        if entry.is_dir(follow_symlinks=False):
                            if (
                                not prefix
                                and paths.size_table_key(entry.name)
                                == paths.size_table_key(".next")
                            ):
                                continue
                            relative = f"{prefix}/{entry.name}" if prefix else entry.name
                            stack.append((path, relative))
                        elif entry.is_file(follow_symlinks=False):
                            relative = f"{prefix}/{entry.name}" if prefix else entry.name
                            sizes[paths.size_table_key(relative)] = entry.stat(
                                follow_symlinks=False
                            ).st_size
                        else:
                            raise ValueError(f"活树包含非普通文件条目: {path}")
            except OSError as exc:
                raise OSError(f"无法遍历活树目录: {directory} ({exc})") from exc
        self._game_files = sizes
        return sizes

    def scanned_files(self) -> dict[str, int] | None:
        """返回最近一次发布前校验的活树文件大小表（相对游戏根）。

        只有 ``verify_staging`` 触发过整树扫描时才有值；回收规划复用它可跳过
        重复扫描。表按游戏根相对路径记录，调用方必须保证扫描后资产未变。

        Returns:
            dict[str, int] | None: 相对路径到字节数；尚未扫描时为 ``None``。
        """
        return self._game_files

    def verify_staging(self, *, trusted_existing: bool = False) -> VerifyReport:
        """按暂存口径校验暂存目录,并记录本次发布闸门。

        核对**物理完整性**:条目文件的存在与字节数、版本化索引的 SHA-256，以及
        ``complete=True`` 的条目至少有一个文件；实际文件集合必须恰好等于记账集合
        与 ``index.json`` 的并集，且每个 ``viewer-ext/`` 文件都必须被索引引用。
        路径安全由一次活树遍历统一确认，不再对每个文件重复解析路径。依赖闭包不在
        此判定(见 :mod:`core.library.verify` 模块 docstring 的两处校验深度说明)。

        Args:
            trusted_existing: 调用方已在本次任务开始时整代校验过旧索引时设为真。
                此时已登记在 :meth:`register_existing_index` 里的复用文件不再逐个
                ``stat``，也不做整树遍历；本次新写入的文件仍逐个核对。默认假，
                保持整树扫描的严格口径。

        Returns:
            VerifyReport: 四字段报告(见 :class:`core.library.verify.VerifyReport`);
            ``ok=True`` 才允许 :meth:`publish`。

        Raises:
            OSError: 暂存目录遍历或文件读取失败。

        复杂度:
            时间 O(index 大小 + 活树文件数)，空间 O(index 大小 + 活树文件数)。
        """
        if self._index is None:
            report = VerifyReport(False, 0, ["尚未写入版本化索引"], [])
            self._report = report
            return report
        index_path = self._target_path(f"index/{self.generation}.json")
        report = VerifyReport(False, 0, [], [])
        try:
            self._assert_no_symlink_components(self.game_root, index_path)
            if self._index_payload is None:
                disk_index = GenerationIndex.from_dict(
                    json.loads(index_path.read_text(encoding="utf-8"))
                )
            else:
                actual_size, actual_digest = _hash_file(index_path)
                expected_size, expected_digest = self._index_payload
                if actual_size != expected_size or actual_digest != expected_digest:
                    raise ValueError("内容与写入时记录不一致")
                disk_index = self._index
        except (OSError, ValueError, TypeError, KeyError) as exc:
            report.failures.append(f"版本化索引无法读取: {index_path}({exc})")
        else:
            if disk_index != self._index:
                report.failures.append(f"版本化索引与当前 writer 记录不一致: {index_path}")
            if (disk_index.schema, disk_index.game, disk_index.generation) != (
                schema.SCHEMA, self.game, self.generation
            ):
                report.failures.append("版本化索引身份与当前 writer 不一致")
            seen_keys: set[str] = set()
            referenced: set[str] = set()
            game_files: dict[str, int] | None = None
            tree_failed = False
            for entry in disk_index.entries:
                if entry.key in seen_keys:
                    report.failures.append(f"索引 key 重复: {entry.key!r}")
                seen_keys.add(entry.key)
                if entry.complete and not entry.files:
                    report.failures.append(
                        f"无文件:条目 {entry.key} 声明 complete=true 却没有任何文件"
                    )
                for library_file in entry.files:
                    try:
                        relpath = paths.normalize_relative(library_file.path)
                    except (TypeError, ValueError) as exc:
                        report.failures.append(f"非法路径:条目 {entry.key} 的 {library_file.path!r} ({exc})")
                        continue
                    referenced.add(relpath)
                    if relpath in self._staged_derived:
                        target = self.derived_staging.joinpath(*relpath.split("/"))
                        try:
                            self._assert_no_symlink_components(self.derived_staging, target)
                            self._assert_within(self.derived_staging, target)
                        except ValueError as exc:
                            report.failures.append(f"路径不安全:条目 {entry.key} -> {relpath} ({exc})")
                            continue
                        if not target.is_file():
                            report.failures.append(f"缺文件:条目 {entry.key} -> {relpath}")
                            continue
                        report.checked += 1
                        actual_size = target.stat().st_size
                        if actual_size != library_file.bytes:
                            report.failures.append(
                                f"字节数不符:条目 {entry.key} -> {relpath}"
                                f"(记录 {library_file.bytes},实际 {actual_size})"
                            )
                        continue
                    if trusted_existing:
                        # 旧索引已在任务开始时整代校验；复用条目不再逐个 stat，
                        # 也不为它们遍历整棵树。新写入的文件仍按路径核对。
                        if relpath in (self._known_files or {}):
                            report.checked += 1
                            continue
                        target = self._target_path(relpath)
                        try:
                            info = os.stat(target, follow_symlinks=False)
                        except OSError:
                            report.failures.append(f"缺文件:条目 {entry.key} -> {relpath}")
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            label = "符号链接" if stat.S_ISLNK(info.st_mode) else "非普通文件"
                            report.failures.append(f"{label}:条目 {entry.key} -> {relpath}")
                            continue
                        report.checked += 1
                        if info.st_size != library_file.bytes:
                            report.failures.append(
                                f"字节数不符:条目 {entry.key} -> {relpath}"
                                f"(记录 {library_file.bytes},实际 {info.st_size})"
                            )
                        continue
                    if tree_failed:
                        continue
                    if game_files is None:
                        try:
                            game_files = self._scan_game_files()
                        except ValueError as exc:
                            report.failures.append(f"活树无法安全遍历: {exc}")
                            tree_failed = True
                            continue
                    key = paths.size_table_key(relpath)
                    measured_size = game_files.get(key)
                    if measured_size is None:
                        report.failures.append(f"缺文件:条目 {entry.key} -> {relpath}")
                        continue
                    report.checked += 1
                    if measured_size != library_file.bytes:
                        report.failures.append(
                            f"字节数不符:条目 {entry.key} -> {relpath}"
                            f"(记录 {library_file.bytes},实际 {measured_size})"
                        )
            actual_staged: set[str] = set()
            if self.derived_staging.exists():
                if self.derived_staging.is_symlink():
                    report.failures.append("派生暂存目录是符号链接")
                else:
                    marker = self.derived_staging / ".transaction.json"
                    for path in self.derived_staging.rglob("*"):
                        if path.is_symlink():
                            report.failures.append(f"派生暂存包含符号链接: {path}")
                            continue
                        if not path.is_file() or path == marker:
                            continue
                        relative = path.relative_to(self.derived_staging).as_posix()
                        actual_staged.add(relative)
                        expected = self._written_digests.get(relative)
                        if expected is None:
                            report.failures.append(f"派生暂存文件未登记: {relative}")
                        elif path.stat().st_size != expected[1]:
                            report.failures.append(f"派生暂存字节数不符: {relative}")
                        if relative not in referenced:
                            report.checked += 1
            if actual_staged != self._staged_derived:
                report.failures.append(
                    "派生暂存文件集合与 writer 记账不一致"
                )
            for relpath in sorted(self._staged_derived - referenced):
                if relpath.startswith("viewer-ext/"):
                    report.failures.append(f"观看扩展未被索引引用: {relpath}")
                elif relpath.startswith("native-ui/"):
                    report.failures.append(f"原生 UI 文件未被索引引用: {relpath}")
            for relative in sorted(self._staged_removals):
                if relative in self._staged_derived:
                    report.failures.append(f"派生路径同时登记为写入与删除: {relative}")
                    continue
                target = self._target_path(relative)
                if target.is_symlink() or (target.exists() and not target.is_file()):
                    report.failures.append(f"派生删除目标不安全: {relative}")
        report.ok = not report.failures
        self._report = report
        return report

    def publish(self) -> None:
        """兼容包装：提交索引后物化派生文件。

        等价于依次调用 :meth:`commit` 与 :meth:`materialize_derived`，保留给只走
        ``write_index`` → ``publish`` 的独立写入工具。采集主流程显式分两步调用，
        以便在两步之间记录进度。

        Raises:
            RuntimeError: 尚未写入索引，或提交前快速校验失败。
            OSError: 清单写入或派生文件替换失败。

        复杂度:
            时间 O(索引大小 + 引用文件数 + 派生文件数)，空间 O(索引大小)。
        """
        if self._index is None:
            raise RuntimeError("尚未写入可提交索引")
        self.commit(self._index)
        self.materialize_derived()

    def commit(
        self,
        index: GenerationIndex,
        report: VerifyReport | None = None,
    ) -> manifest.Manifest:
        """重新快速校验磁盘内容后，原子切换清单到本次版本化索引。

        Args:
            index: 必须与本 writer 写入的索引完全一致。
            report: 可选的、紧邻本次提交完成的校验报告。采集主流程在提交前已经
                调用 ``verify_staging``，传入同一份报告可避免对整树文件再扫一遍；
                其他调用方不传时仍在本方法内重新校验。

        Returns:
            manifest.Manifest: 原子提交后的清单对象。

        Raises:
            RuntimeError: 索引不匹配、校验报告失败或快速校验未通过。
            OSError: 清单写入失败，旧清单指针保持不变。

        复杂度:
            时间 O(index 大小 + 引用文件数)，空间 O(index 大小)。
        """
        if self._index is None or index != self._index:
            raise RuntimeError("提交索引与本 writer 写入的版本化索引不一致")
        if report is None:
            report = self.verify_staging()
        if not report.ok:
            raise RuntimeError(
                f"提交前快速校验失败: {summarize_failures(report.failures)}"
            )
        # 派生文件表先完整落盘，再切清单指针；这样指针提交后崩溃也能按标记恢复。
        self._flush_next_marker()
        result = manifest.commit(
            self.library_root,
            self.game,
            generation=self.generation,
            index_path=f"{self.game}/index/{self.generation}.json",
            index=index,
            # 上面的 verify_staging 已核对磁盘索引哈希与内存内容；这里直接复用，
            # 避免对 230k 条的大索引再做两次整份解析。
            disk_index=self._index,
        )
        self._committed = True
        self._published = True
        return result

    def materialize_derived(self) -> int:
        """在清单提交后逐个替换派生文件并清理 `.next`。

        Returns:
            int: 本次完成物化的文件数。

        Raises:
            RuntimeError: 清单尚未指向本次版本。
            OSError: 文件替换失败；剩余暂存保留，供恢复逻辑续做。

        复杂度:
            时间 O(派生文件数)，空间 O(文件数)。
        """
        if not self._committed:
            current = manifest.read_manifest(self.library_root)
            active = next(
                (item for item in (current.games if current else []) if item.id == self.game),
                None,
            )
            if active is None or active.generation != self.generation:
                raise RuntimeError("派生文件只能在清单提交后物化")
            self._committed = True
        self._flush_next_marker()
        return self._materialize_staged_tree()

    def rollback_publish(self) -> None:
        """回滚**本 writer 已发布的**那一代(删除代际目录),不动其它代际。

        用于「``publish`` 成功但切指针失败」:指针未指向该代际时把它删掉,恢复发布前状态。

        Args:
            None

        Returns:
            None

        Raises:
            RuntimeError: 本 writer 尚未发布(拒绝误删他人代际)。

        复杂度:
            时间 O(该代际目录条目数),空间 O(1)。
        """
        raise RuntimeError("清单提交是不可回滚的提交点；保留索引和资产供恢复或后续 GC")

    def abort(self) -> None:
        """放弃本次事务:**只删本次暂存目录**,不动代际目录与指针。

        幂等:暂存目录已不存在(如已发布或已清理)时为无操作,不抛异常 —— 便于在
        统一的 ``except`` 收尾路径里无条件调用。

        Args:
            None

        Returns:
            None

        复杂度:
            时间 O(暂存目录条目数),空间 O(1)。
        """
        if not self._committed:
            self._remove_derived_staging()


def sweep_staging(library_root: str | Path, min_age_seconds: float = 0.0) -> int:
    """清理 ``<library_root>/.staging`` 下年龄达标的遗留条目。

    年龄 = ``now - mtime``;``min_age_seconds`` 用于避免误删**正在写入**的事务
    (默认 ``0.0`` 即全部清理)。目录整体删除;非目录条目直接 unlink。

    Args:
        library_root: 库根目录。
        min_age_seconds: 最小年龄(秒);年龄小于它的一律保留。

    Returns:
        int: 实际删除的条目数(``.staging`` 不存在时为 ``0``)。

    Raises:
        OSError: 删除失败(不吞错,避免"以为清理了")。

    复杂度:
        时间 O(暂存条目数 + 被删内容总量),空间 O(1)。
    """
    base = Path(library_root) / STAGING_DIR
    if not base.is_dir():
        return 0
    now = time.time()
    removed = 0
    for child in sorted(base.iterdir()):
        try:
            age = now - child.stat().st_mtime
        except OSError:
            continue  # 竞态消失的条目跳过,不影响其余清理
        if age < min_age_seconds:
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed += 1
    return removed


def list_orphan_generations(library_root: str | Path, game: str) -> list[str]:
    """列出 ``game`` 下**未被 ``manifest.json`` 指向**的代际目录名。

    覆盖「``publish`` 与 ``activate`` 之间硬崩溃」窗口:这类代际已落盘但无人引用。
    **只报告,不删除**(删库风险更大);返回排序后的目录名列表。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        list[str]: 未被引用的代际目录名(升序);``generations/<game>/`` 不存在时为 ``[]``;
        清单缺失(空库)时全部代际目录都算孤立。

    Raises:
        IncompatibleLibrary: 既有 ``manifest.json`` 的 schema 不兼容(不当作空库)。

    复杂度:
        时间 O(该游戏代际目录条目数 + 清单大小),空间同阶。
    """
    root = Path(library_root)
    base = root / GENERATIONS_DIR / game
    if not base.is_dir():
        return []
    current = manifest.read_manifest(root)
    active = {entry.generation for entry in current.games if entry.id == game} if current else set()
    return sorted(
        child.name for child in base.iterdir() if child.is_dir() and child.name not in active
    )
