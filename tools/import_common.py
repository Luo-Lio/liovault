"""资源包读取的公共底层：定位包根、安全读文件、索引与目录的通用小工具。

这里只放不依赖具体游戏结构的逻辑。各游戏的派生目录合并放在
``games/<game>/import_package.py``，导入事务仍在 ``tools/library_import.py``。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from typing import IO, Any

from core.library import schema
from core.library.layout import derived_file_path
from core.library.paths import normalize_relative
from core.library.schema import GenerationIndex, Manifest, SourceRef

#: 索引文件名 ``g<数字>.json``。
GENERATION_FILE = re.compile(r"g([0-9]+)\.json\Z")

#: 按需下载写入的增量观看清单在游戏树里的稳定相对路径。
VIEW_OVERLAY_PATH = "derived/view/overlay.json"

_CHUNK_SIZE = 1024 * 1024

#: 来源模式白名单；派生目录里出现未知值时回退到官方来源。
SOURCE_MODES = frozenset({"official_cdn", "offline_snapshot"})

_LOCAL_DERIVED_SCOPE: ContextVar[dict[str, Any] | None] = ContextVar(
    "liovault_local_derived_scope", default=None
)


class PackageError(RuntimeError):
    """资源包无效、无法读取或无法安全导入。"""


class PackageReader:
    """不解压资源包，按安全相对路径读取 ZIP 成员或目录文件。"""

    def __init__(self, package_path: str | os.PathLike[str]) -> None:
        try:
            self.path = Path(package_path)
        except (TypeError, ValueError) as exc:
            raise PackageError("资源包路径无效") from exc
        if not self.path.is_absolute():
            raise PackageError("资源包路径必须是绝对路径")
        if not self.path.exists():
            raise PackageError(f"资源包路径不存在: {self.path}")
        self.archive: zipfile.ZipFile | None = None
        self.directory: Path | None
        self.kind = "directory" if self.path.is_dir() else "zip"
        if self.path.is_dir():
            self.directory = self.path.resolve()
            self._members: set[str] | None = None
            self._zip_infos: dict[str, zipfile.ZipInfo] = {}
        elif self.path.is_file():
            self.directory = None
            try:
                self.archive = zipfile.ZipFile(self.path, "r")
                infos: dict[str, zipfile.ZipInfo] = {}
                for info in self.archive.infolist():
                    if info.is_dir():
                        continue
                    if info.filename in infos:
                        raise PackageError(f"ZIP 中存在重复路径: {info.filename}")
                    infos[info.filename] = info
                self._zip_infos = infos
                self._members = set(infos)
            except PackageError:
                self.close()
                raise
            except (OSError, zipfile.BadZipFile, ValueError) as exc:
                self.close()
                raise PackageError(f"ZIP 资源包损坏或无法读取: {self.path}") from exc
        else:
            raise PackageError(f"资源包路径既不是文件也不是目录: {self.path}")
        self.root_prefix = ""
        self.index_path = ""
        self.derived: dict[str, str] = {}

    def close(self) -> None:
        """关闭 ZIP 句柄；目录包无操作。"""
        if self.archive is not None:
            self.archive.close()
            self.archive = None

    def __enter__(self) -> PackageReader:
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def _directory_members(self) -> set[str]:
        """只遍历根下四层目录，覆盖最多三层包前缀及其 index/derived 目录。"""
        assert self.directory is not None
        names: set[str] = set()
        for current, dirs, files in os.walk(self.directory, followlinks=False):
            current_path = Path(current)
            depth = len(current_path.relative_to(self.directory).parts)
            dirs[:] = [name for name in dirs if not (current_path / name).is_symlink()]
            for name in files:
                candidate = current_path / name
                names.add(candidate.relative_to(self.directory).as_posix())
            if depth >= 4:
                dirs[:] = []
        return names

    def _package_member(self, relative: str) -> str:
        safe = normalize_relative(relative)
        return f"{self.root_prefix}/{safe}" if self.root_prefix else safe

    def _directory_path(self, member: str) -> Path:
        assert self.directory is not None
        safe = normalize_relative(member)
        candidate = self.directory.joinpath(*safe.split("/"))
        cursor = self.directory
        for part in safe.split("/"):
            cursor = cursor / part
            if cursor.is_symlink():
                raise PackageError(f"资源包路径包含符号链接: {member}")
        try:
            candidate.resolve().relative_to(self.directory)
        except ValueError as exc:
            raise PackageError(f"资源包路径越出包目录: {member}") from exc
        return candidate

    def locate(
        self, requirements: Mapping[str, str], *, require_index: bool = True
    ) -> None:
        """定位索引与游戏元数据同属的包根，最多接受三层外包目录。

        没有 ``index/gNNNN.json`` 的旧资源包可传 ``require_index=False``：
        按 ``requirements`` 里的目录文件定位包根，``index_path`` 留空，由导入
        流程按文件清单重建条目。

        Args:
            requirements: ``名称 -> 相对包根路径``；包根必须同时包含这些文件。
            require_index: 是否要求包内存在 ``index/gNNNN.json``。

        Raises:
            PackageError: 找不到完整游戏树，或同层存在多个候选根。
        """
        required_values = list(requirements.values())
        members = self._members if self._members is not None else self._directory_members()
        prefixes: set[str] = set()
        for name in members:
            if "\\" in name or name.startswith("/"):
                continue
            parts = name.split("/")
            for position in range(min(4, len(parts) - 1)):
                if parts[position] != "index" or not GENERATION_FILE.fullmatch(parts[position + 1]):
                    continue
                prefix_parts = parts[:position]
                if len(prefix_parts) <= 3:
                    prefixes.add("/".join(prefix_parts))

        def present(prefix: str, relative: str) -> bool:
            candidate = f"{prefix}/{relative}" if prefix else relative
            return candidate in members

        matches = [
            prefix for prefix in prefixes
            if all(present(prefix, relative) for relative in required_values)
        ]
        if not matches and not require_index and not prefixes:
            # 没有索引的旧包：从各必需文件的位置反推共同包根。
            candidates: set[str] | None = None
            for relative in required_values:
                found: set[str] = set()
                for name in members:
                    if name == relative:
                        found.add("")
                    elif name.endswith("/" + relative):
                        found.add(name[: -len(relative) - 1])
                candidates = found if candidates is None else (candidates & found)
            matches = sorted(candidates or ())
        if not matches:
            expected = "、".join(required_values)
            if require_index:
                raise PackageError(f"资源包中找不到 index/gNNNN.json 与 {expected}")
            raise PackageError(f"资源包中找不到 {expected}")
        # 先选最外层匹配根；同层多个完整游戏树属于歧义包，拒绝猜测。
        matches.sort(key=lambda item: (item.count("/") + (1 if item else 0), item))
        shallowest = matches[0].count("/") + (1 if matches[0] else 0)
        same_depth = [item for item in matches if item.count("/") + (1 if item else 0) == shallowest]
        if len(same_depth) != 1:
            raise PackageError("资源包包含多个可用游戏树，无法判定导入根目录")
        self.root_prefix = matches[0]
        self.derived = dict(requirements.items())
        index_prefix = f"{self.root_prefix}/index/" if self.root_prefix else "index/"
        available = [
            name for name in members
            if name.startswith(index_prefix) and GENERATION_FILE.fullmatch(name[len(index_prefix):])
        ]
        if not available:
            if require_index:
                raise PackageError("资源包中缺少 index/gNNNN.json")
            self.index_path = ""
            return

        def generation_number(name: str) -> int:
            match = GENERATION_FILE.fullmatch(name[len(index_prefix):])
            if match is None:
                raise PackageError(f"资源包中的索引文件名无效: {name}")
            return int(match.group(1))

        full_index_path = max(available, key=generation_number)
        self.index_path = "index/" + full_index_path[len(index_prefix):]

    def walk_files(self) -> list[str]:
        """列出包根下的全部文件相对路径（POSIX 分隔、已排序）。

        只返回包根内的普通文件，不跟随符号链接；目录包的遍历深度不设上限。

        Returns:
            list[str]: 相对包根的文件路径。
        """
        prefix = f"{self.root_prefix}/" if self.root_prefix else ""
        if self.directory is not None:
            start = (
                self.directory.joinpath(*prefix.rstrip("/").split("/"))
                if prefix else self.directory
            )
            result: list[str] = []
            for current, dirs, files in os.walk(start, followlinks=False):
                current_path = Path(current)
                dirs[:] = [name for name in dirs if not (current_path / name).is_symlink()]
                for name in files:
                    candidate = current_path / name
                    if candidate.is_symlink():
                        continue
                    result.append(candidate.relative_to(self.directory).as_posix())
            return sorted(result)
        assert self._members is not None
        return sorted(name for name in self._members if name.startswith(prefix))

    def exists(self, relative: str) -> bool:
        """判断包内是否存在该文件；符号链接按错误处理。"""
        member = self._package_member(relative)
        if self.directory is not None:
            return self._directory_path(member).is_file()
        info = self._zip_infos.get(member)
        if info is None:
            return False
        if stat.S_ISLNK(info.external_attr >> 16):
            raise PackageError(f"ZIP 资源包包含符号链接: {relative}")
        return True

    @contextmanager
    def open(self, relative: str) -> Iterator[IO[bytes]]:
        """以二进制流打开包内文件，路径越界或损坏时抛 :class:`PackageError`。"""
        member = self._package_member(relative)
        try:
            if self.directory is not None:
                source = self._directory_path(member)
                if not source.is_file():
                    raise FileNotFoundError(member)
                with source.open("rb") as stream:
                    yield stream
                return
            info = self._zip_infos.get(member)
            if info is None:
                raise FileNotFoundError(member)
            if stat.S_ISLNK(info.external_attr >> 16):
                raise PackageError(f"ZIP 资源包包含符号链接: {relative}")
            assert self.archive is not None
            with self.archive.open(info, "r") as stream:
                yield stream
        except PackageError:
            raise
        except (OSError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
            raise PackageError(f"无法读取资源包文件 {relative}: {exc}") from exc

    def read_bytes(self, relative: str) -> bytes:
        """读取包内文件全部字节。"""
        with self.open(relative) as stream:
            return stream.read()

    def read_json(self, relative: str, label: str) -> dict[str, Any]:
        """读取并解析包内 JSON 对象。"""
        return json_document(self, relative, label)


def json_document(reader: PackageReader, relative: str, label: str) -> dict[str, Any]:
    """读取包内 JSON 文档并校验顶层是对象。"""
    try:
        document = json.loads(reader.read_bytes(relative).decode("utf-8"))
    except PackageError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        raise PackageError(f"{label}无法解析: {exc}") from exc
    if not isinstance(document, dict):
        raise PackageError(f"{label}必须是 JSON 对象")
    return document


def load_index(reader: PackageReader, game: str) -> GenerationIndex:
    """读取包内核验代际索引的身份与重复 key。"""
    index_raw = json_document(reader, reader.index_path, "GenerationIndex")
    filename = PurePosixPath(reader.index_path).name
    filename_generation = filename[:-5]
    if type(index_raw.get("schema")) is not int or index_raw.get("schema") != schema.SCHEMA:
        raise PackageError(f"资源包索引 schema 不兼容: {index_raw.get('schema')!r}")
    if index_raw.get("game") != game:
        raise PackageError(
            f"资源包索引游戏身份不匹配: {index_raw.get('game')!r}，预期 {game!r}"
        )
    if index_raw.get("generation") != filename_generation:
        raise PackageError("资源包索引 generation 与文件名不一致")
    try:
        index = GenerationIndex.from_dict(index_raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise PackageError(f"资源包索引格式无效: {exc}") from exc
    seen: set[str] = set()
    for entry in index.entries:
        if not isinstance(entry.key, str) or not entry.key:
            raise PackageError("资源包索引含无效 key")
        if entry.key in seen:
            raise PackageError(f"资源包索引 key 重复: {entry.key}")
        seen.add(entry.key)
    return index


def validate_catalog_identity(
    catalog: dict[str, Any], index: GenerationIndex, label: str = "derived/catalog.json"
) -> None:
    """校验 catalog 与索引同代、同游戏、同来源。"""
    if type(catalog.get("schema")) is not int or catalog.get("schema") != schema.SCHEMA:
        raise PackageError(f"{label} 的 schema 不兼容: {catalog.get('schema')!r}")
    if catalog.get("game") != index.game:
        raise PackageError(f"{label} 的游戏身份不匹配: {catalog.get('game')!r}")
    if catalog.get("generation") != index.generation:
        raise PackageError(f"{label} 的 generation 与索引不一致")
    if catalog.get("source") != index.source.to_dict():
        raise PackageError(f"{label} 的 source 与索引 source 不一致")


def derived_path(value: Any) -> str:
    """把派生目录路径规范成 ``derived/...`` 形式。"""
    if not isinstance(value, str) or not value:
        raise PackageError("派生文件路径必须是非空字符串")
    try:
        safe = normalize_relative(value)
    except ValueError as exc:
        raise PackageError(f"派生文件路径不安全: {value!r}") from exc
    if safe.startswith("derived/"):
        return safe
    return f"derived/{safe}"


def read_local_derived(library_root: Path, game: str, relative: str) -> bytes | None:
    """读取本地当前代际的派生文件；缺失或不可读时返回 ``None``。"""
    try:
        path = derived_file_path(library_root, game, relative)
        if not path.is_file() or path.is_symlink():
            return None
        return path.read_bytes()
    except (OSError, ValueError):
        return None


def local_derived_exists(library_root: Path, game: str, relative: str) -> bool:
    """判断本地当前代际是否存在该派生文件。"""
    if relative.startswith("derived/"):
        relative = relative[len("derived/"):]
    scope = _LOCAL_DERIVED_SCOPE.get()
    cached: dict[str, bool] | None = None
    manifest = None
    if (
        scope is not None
        and scope["root"] == Path(library_root)
        and scope["game"] == game
        and scope["manifest_loaded"]
    ):
        cached = scope["exists"]
        if relative in cached:
            return cached[relative]
        manifest = scope["manifest"]
    try:
        path = derived_file_path(library_root, game, relative, manifest=manifest)
        result = path.is_file() and not path.is_symlink()
    except (OSError, ValueError):
        result = False
    if cached is not None:
        cached[relative] = result
    return result


@contextmanager
def local_derived_cache(library_root: Path, game: str) -> Iterator[None]:
    """在单次导入内缓存派生文件检查，不跨请求保留状态。"""
    token = _LOCAL_DERIVED_SCOPE.set({
        "root": Path(library_root),
        "game": game,
        "manifest_loaded": False,
        "manifest": None,
        "exists": {},
    })
    try:
        yield
    finally:
        _LOCAL_DERIVED_SCOPE.reset(token)


def cache_local_derived_manifest(
    library_root: Path, game: str, manifest: Manifest | None
) -> None:
    """复用导入编排已解析的清单，避免派生路径查询重新读取磁盘。"""
    scope = _LOCAL_DERIVED_SCOPE.get()
    if scope is None or scope["root"] != Path(library_root) or scope["game"] != game:
        return
    scope["manifest"] = manifest or Manifest(schema.SCHEMA, "", "", [])
    scope["manifest_loaded"] = True


def read_local_json(library_root: Path, game: str, relative: str) -> dict[str, Any] | None:
    """读取本地派生 JSON 对象；缺失或不是对象时返回 ``None``。"""
    payload = read_local_derived(library_root, game, derived_path(relative))
    if payload is None:
        return None
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return document if isinstance(document, dict) else None


def merge_catalog_rows(
    package_rows: list[Any], local_rows: list[Any], key_field: str
) -> list[dict[str, Any]]:
    """按 key 字段合并目录行：包内优先，本地补缺。"""
    result: list[dict[str, Any]] = []
    positions: dict[str, int] = {}
    for rows in (package_rows, local_rows):
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = row.get(key_field)
            if key is None:
                continue
            text_key = str(key)
            if text_key in positions:
                continue
            positions[text_key] = len(result)
            result.append(dict(row))
    return result


def source_is_empty(source: SourceRef) -> bool:
    """判断来源身份是否缺版本或目录摘要。"""
    return not source.asset_version.strip() or not source.catalog_hash.strip()


def merge_entries(
    local: GenerationIndex | None, imported: list[Any]
) -> list[Any]:
    """把导入条目合并进本地索引；同类 key 由导入条目覆盖。"""
    ordered: list[Any] = []
    positions: dict[str, int] = {}
    if local is not None:
        for entry in local.entries:
            clone = schema.IndexEntry.from_dict(entry.to_dict())
            positions[clone.key] = len(ordered)
            ordered.append(clone)
    imported_by_key: dict[str, Any] = {}
    for entry in imported:
        imported_by_key[entry.key] = schema.IndexEntry.from_dict(entry.to_dict())
    for key in sorted(imported_by_key):
        entry = imported_by_key[key]
        if key in positions:
            local_entry = ordered[positions[key]]
            # 包内条目没有文件时不要抹掉本地已有文件:否则一次导入会把
            # 本机可播放的 BGM、语音降级成空条目。
            if not entry.files and local_entry.files:
                continue
            ordered[positions[key]] = entry
        else:
            positions[key] = len(ordered)
            ordered.append(entry)
    present = {entry.key for entry in ordered}
    for entry in ordered:
        # 重算本导入器标记的依赖缺口，避免把已补齐的依赖仍列为缺失。
        issues = [
            issue for issue in entry.closure_issues
            if not issue.startswith("import-missing:")
        ]
        missing = [dependency for dependency in entry.depends_on if dependency not in present]
        for dependency in missing:
            marker = f"import-missing:{dependency}"
            if marker not in issues:
                issues.append(marker)
        if missing:
            entry.complete = False
        entry.closure_issues = issues
    return ordered


def _hash_package_member(reader: PackageReader, relative: str) -> tuple[int, str]:
    """读取包内文件一次,返回真实字节数与 SHA-256。

    增量清单的文件记录只有路径与角色,没有字节数和摘要;导入前必须从包里
    实际读取补齐,后续的摘要校验才不会把它们当成无效条目。

    Args:
        reader: 已定位包根的资源包读取器。
        relative: 包根相对的包内路径。

    Returns:
        tuple: (字节数, 十六进制 SHA-256)。

    Raises:
        PackageError: 文件读不出来。
    """
    digest = hashlib.sha256()
    size = 0
    with reader.open(relative) as stream:
        while True:
            block = stream.read(_CHUNK_SIZE)
            if not block:
                break
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def read_overlay_entries(
    reader: PackageReader, game: str, generation: str
) -> tuple[list[Any], list[str]]:
    """读取包内的增量观看清单并还原成带真实文件记录的索引条目。

    按需下载的条目只存在于 ``derived/view/overlay.json``,不写进代际索引;
    只导入索引和素材会把它们整批留在旧库。这里把清单条目读出来,文件记录按
    包内实际内容补齐字节数与摘要,交给后面的选择与合并流程。同 key 多条按
    文件路径合并。清单代际与包索引不一致、条目损坏或引用的文件不在包里时
    只跳过并记警告,不让整次导入失败。

    Args:
        reader: 已定位包根的资源包读取器。
        game: 游戏 id,用于校验清单身份。
        generation: 包索引的代际号,用于提示代际不一致。

    Returns:
        tuple: (索引条目列表, 警告列表)。

    Raises:
        PackageError: 清单 JSON 无法解析,或身份字段不是该游戏的合法清单。
    """
    if not reader.exists(VIEW_OVERLAY_PATH):
        return [], []
    document = json_document(reader, VIEW_OVERLAY_PATH, "增量观看清单")
    if document.get("schema") != 1:
        raise PackageError(f"增量观看清单 schema 不兼容: {document.get('schema')!r}")
    if document.get("game") != game:
        raise PackageError(
            f"增量观看清单游戏身份不匹配: {document.get('game')!r}，预期 {game!r}"
        )
    rows = document.get("entries")
    if not isinstance(rows, list):
        raise PackageError("增量观看清单 entries 必须是数组")
    warnings: list[str] = []
    overlay_generation = document.get("generation")
    if (
        isinstance(overlay_generation, str)
        and overlay_generation
        and overlay_generation != generation
    ):
        warnings.append(
            f"增量观看清单代际 {overlay_generation} 与包索引 {generation} 不一致，按文件内容导入"
        )
    merged: dict[str, Any] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        if not isinstance(key, str) or not key:
            warnings.append("增量观看清单含缺少 key 的条目，已跳过")
            continue
        files = []
        for item in row.get("files") or []:
            if not isinstance(item, dict):
                continue
            try:
                relative = normalize_relative(item.get("path"))
            except (TypeError, ValueError):
                warnings.append(
                    f"增量条目文件路径不安全，已跳过: {item.get('path')!r}"
                )
                continue
            if not reader.exists(relative):
                warnings.append(f"增量条目文件不在包内，已跳过: {relative}")
                continue
            size, digest = _hash_package_member(reader, relative)
            files.append(
                schema.LibraryFile(
                    relative, str(item.get("role") or ""), size, digest
                )
            )
        if not files:
            continue
        entry = schema.IndexEntry(
            key=key,
            kind=str(row.get("kind") or "other"),
            group=str(row.get("group") or ""),
            tags=[
                tag for tag in (row.get("tags") or [])
                if isinstance(tag, str) and tag
            ],
            files=files,
            source_bundles=[],
            depends_on=[],
            complete=True,
            ext={},
        )
        previous = merged.get(key)
        if previous is None:
            merged[key] = entry
            continue
        # 同一素材多次按需下载时清单里只有一条,这里仍按文件路径去重合并。
        seen = {file.path for file in previous.files}
        previous.files.extend(file for file in entry.files if file.path not in seen)
        for tag in entry.tags:
            if tag not in previous.tags:
                previous.tags.append(tag)
    return [merged[key] for key in sorted(merged)], warnings


def with_overlay_entries(index: GenerationIndex, overlay: list[Any]) -> GenerationIndex:
    """把增量观看条目并进包索引,同 key 保留索引已有文件记录。

    Args:
        index: 包内代际索引。
        overlay: :func:`read_overlay_entries` 还原出的条目;空列表时原样返回。

    Returns:
        GenerationIndex: 合并后的索引,身份字段不变。
    """
    if not overlay:
        return index
    by_key = {
        entry.key: schema.IndexEntry.from_dict(entry.to_dict())
        for entry in index.entries
    }
    order = [entry.key for entry in index.entries]
    for entry in overlay:
        previous = by_key.get(entry.key)
        if previous is None:
            by_key[entry.key] = entry
            order.append(entry.key)
            continue
        seen = {file.path for file in previous.files}
        previous.files.extend(file for file in entry.files if file.path not in seen)
        for tag in entry.tags:
            if tag not in previous.tags:
                previous.tags.append(tag)
    return GenerationIndex(
        index.schema,
        index.game,
        index.generation,
        index.source,
        [by_key[key] for key in order],
    )


def reidentify_derived(
    relative: str, payload: bytes, game: str, generation: str, source: SourceRef
) -> bytes:
    """把派生 JSON 的游戏、代际与来源改写成本次发布值。

    只处理 ``source`` 是对象的文档：那是派生目录的身份字段。TSKX 标题卡
    ``spec.json`` 的 ``source`` 是字符串，观看层的 ``view/*.json`` 只有代际号
    没有来源坐标，这两类原样保留，避免把业务字段替换成来源对象。
    """
    if not relative.lower().endswith(".json"):
        return payload
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError(f"派生 JSON 无法解析: {relative}") from exc
    if not isinstance(document, dict):
        raise PackageError(f"派生 JSON 必须是对象: {relative}")
    if not isinstance(document.get("source"), dict):
        return payload
    document["game"] = game
    document["generation"] = generation
    document["source"] = source.to_dict()
    source_mode = document.get("source_mode")
    if "source_mode" in document and (
        not isinstance(source_mode, str) or source_mode not in SOURCE_MODES
    ):
        document["source_mode"] = "official_cdn"
    if "source_asset_version" in document:
        document["source_asset_version"] = source.asset_version
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


#: 不参与文件还原的游戏树段：索引、派生文档与观看层扩展另有导入路径。
RECOVERY_SKIP_SEGMENTS = frozenset({"index", "derived", "view", "viewer-ext", "logs"})


def read_package_view_entries(reader: PackageReader) -> list[dict[str, Any]]:
    """读取包内观看层索引的条目，单体文档与分片清单都支持。

    只用于还原文件记录，读不到或格式不对时返回空表，不阻断导入。

    Args:
        reader: 已定位包根的资源包读取器。

    Returns:
        list[dict]: 条目映射列表。
    """
    relative = "derived/view/index.json"
    if not reader.exists(relative):
        return []
    try:
        document = json_document(reader, relative, "观看层索引")
    except PackageError:
        return []
    rows = document.get("entries")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    result: list[dict[str, Any]] = []
    shards = document.get("shards")
    for shard in shards if isinstance(shards, list) else []:
        path = shard.get("path") if isinstance(shard, dict) else None
        if not isinstance(path, str) or not path:
            continue
        # 清单里的路径可能是库根相对的稳定路径 derived/<game>/view/...；
        # 包根是游戏树，换算到游戏树内相对路径。
        parts = path.split("/")
        if len(parts) > 3 and parts[0] == "derived" and parts[2] == "view":
            path = "/".join(parts[2:])
        if not reader.exists(path):
            continue
        try:
            part = json_document(reader, path, "观看层分片")
        except PackageError:
            continue
        result.extend(row for row in part.get("entries") or [] if isinstance(row, dict))
    return result


def _known_file_rows(entry_lists: list[list[Any]]) -> dict[str, dict[str, Any]]:
    """把若干条目表展开成 文件路径 -> 条目字段 的映射，先出现的优先。"""
    known: dict[str, dict[str, Any]] = {}
    for entries in entry_lists:
        for entry in entries:
            key = entry.get("key") if isinstance(entry, dict) else getattr(entry, "key", None)
            if not isinstance(key, str) or not key:
                continue
            if isinstance(entry, dict):
                kind = str(entry.get("kind") or "other")
                group = str(entry.get("group") or "")
                tags = [tag for tag in (entry.get("tags") or []) if isinstance(tag, str)]
                files = entry.get("files") or []
            else:
                kind = str(getattr(entry, "kind", "") or "other")
                group = str(getattr(entry, "group", "") or "")
                tags = list(getattr(entry, "tags", []) or [])
                files = getattr(entry, "files", []) or []
            for item in files:
                path = item.get("path") if isinstance(item, dict) else getattr(item, "path", None)
                role = item.get("role") if isinstance(item, dict) else getattr(item, "role", "")
                if not isinstance(path, str) or not path or path in known:
                    continue
                known[path] = {
                    "key": key,
                    "kind": kind,
                    "group": group,
                    "tags": tags,
                    "role": str(role or ""),
                }
    return known


def recover_entries_from_files(
    reader: PackageReader,
    local_index: GenerationIndex | None,
    extra_entry_lists: list[list[Any]],
) -> tuple[list[Any], list[str]]:
    """按本机索引与包内观看清单的文件表，把纯资源包还原成索引条目。

    文件是内容寻址的，路径本身不能反推逻辑分组；只有已经知道路径属于哪个
    条目时才能确定还原。先按本机活动索引，再按包内观看清单与增量清单建立
    文件表，命中后从包里实际读取补齐字节数与摘要。

    Args:
        reader: 已定位包根的资源包读取器。
        local_index: 本机活动索引；空库为 ``None``。
        extra_entry_lists: 包内观看层索引、增量清单等条目表，按优先级排列。

    Returns:
        tuple: (还原出的索引条目, 无法归属的文件路径)。

    复杂度:
        时间 O(包内文件数 + 命中文件字节数)，空间 O(命中条目数)。
    """
    known = _known_file_rows([
        list(local_index.entries) if local_index is not None else [],
        *extra_entry_lists,
    ])
    entries: dict[str, Any] = {}
    unmatched: list[str] = []
    for relative in reader.walk_files():
        first = relative.split("/", 1)[0]
        if first in RECOVERY_SKIP_SEGMENTS or relative in {"manifest.json", ".seed-published"}:
            continue
        row = known.get(relative)
        if row is None:
            unmatched.append(relative)
            continue
        size, digest = _hash_package_member(reader, relative)
        entry = entries.get(row["key"])
        if entry is None:
            entry = schema.IndexEntry(
                key=row["key"],
                kind=row["kind"],
                group=row["group"],
                tags=list(row["tags"]),
                files=[],
                source_bundles=[],
                depends_on=[],
                complete=True,
                ext={},
            )
            entries[row["key"]] = entry
        entry.files.append(schema.LibraryFile(relative, row["role"], size, digest))
    return [entries[key] for key in sorted(entries)], unmatched
