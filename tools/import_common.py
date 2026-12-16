"""资源包读取的公共底层：定位包根、安全读文件、索引与目录的通用小工具。

这里只放不依赖具体游戏结构的逻辑。各游戏的派生目录合并放在
``games/<game>/import_package.py``，导入事务仍在 ``tools/library_import.py``。
"""

from __future__ import annotations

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

    def locate(self, requirements: Mapping[str, str]) -> None:
        """定位索引与游戏元数据同属的包根，最多接受三层外包目录。

        Args:
            requirements: ``名称 -> 相对包根路径``；包根必须同时包含索引与这些文件。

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
        if not matches:
            expected = "、".join(required_values)
            raise PackageError(f"资源包中找不到 index/gNNNN.json 与 {expected}")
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
            raise PackageError("资源包中缺少 index/gNNNN.json")

        def generation_number(name: str) -> int:
            match = GENERATION_FILE.fullmatch(name[len(index_prefix):])
            if match is None:
                raise PackageError(f"资源包中的索引文件名无效: {name}")
            return int(match.group(1))

        full_index_path = max(available, key=generation_number)
        self.index_path = "index/" + full_index_path[len(index_prefix):]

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
