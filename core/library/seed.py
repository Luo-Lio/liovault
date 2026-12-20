"""插件发布时元数据快照的校验与落库。

插件包可在 ``seed/`` 下携带一份发布时的目录快照：完整代际索引、观看层
派生文档、少量头像与官方下载清单。安装或首次启动时，主程序把快照发布成
一个 ``metadata=true`` 的代际，让游戏页立刻能显示角色名、头像与剧情标题；
素材仍然按需下载或从资源包导入。

快照只允许写入 ``index.json``、``derived/**``、``assets/**``、``story/**``、
``native-ui/**`` 与 ``catalog/**``；索引中的每个文件都必须出现在快照文件表里，
避免发布出指向不存在文件的代际。``catalog/**`` 不进游戏树，发布时解压到
``<data-root>/data/cache/<game>/catalog/``，供按需下载绑定官方 Addressables
目录；DOTABYSS 这类需要 catalog 才能取包的游戏缺它时只能等一次完整更新。
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import os
import shutil
import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import fsutil
from core.library import manifest as library_manifest
from core.library import paths
from core.library.schema import SCHEMA, GenerationIndex, SourceRef

#: 插件包内的快照目录名与描述文件名。
SEED_DIR = "seed"
SEED_META = "seed.json"

#: 元数据代际的发布标记；内容为本次快照 ``seed.json`` 的 SHA-256。
#: 旧快照没有这个文件，升级后会重发一次，把新的目录状态带进已有空库。
SEED_MARKER = ".seed-published"

#: 快照描述格式版本。
SEED_SCHEMA = 1

#: 快照总字节与单文件字节上限；与插件包上限保持一致，便于安装前发现问题。
MAX_SEED_BYTES = 512 * 1024 * 1024
MAX_SEED_FILE_BYTES = 128 * 1024 * 1024

#: 快照可写入的前缀。``story/`` 用于 TSKX 编译后的章节标题清单，
#: ``native-ui/`` 用于播放器读取的原生界面规格与贴图；``catalog/`` 是下载
#: 缓存前置文件，发布到 cache 而不是游戏树；其余播放素材仍按需下载。
_ALLOWED_PREFIXES = ("derived/", "assets/", "story/", "native-ui/", "catalog/")

#: 同一进程内的发布串行化；插件安装与启动补发布可能同时触发。
_PUBLISH_LOCK = threading.Lock()


class SeedError(RuntimeError):
    """快照描述、文件或索引不合法。"""


@dataclass(frozen=True)
class SeedResult:
    """一次快照发布的结果。

    Attributes:
        status: ``published`` / ``existing`` / ``skipped``。
        game: 游戏 id。
        generation: 快照代际 id。
        entries: 索引条目数。
        bytes: 实际复制到游戏树的字节数（不含下载缓存与 catalog）。
        warnings: 不阻断发布的问题说明。
        catalogs: 本次写入下载缓存根的 catalog 文件数。
        reason: ``skipped`` 时的原因。
    """

    status: str
    game: str
    generation: str = ""
    entries: int = 0
    bytes: int = 0
    warnings: tuple[str, ...] = ()
    catalogs: int = 0
    reason: str = ""


def _read_json(path: Path) -> Any:
    """读取 UTF-8 JSON；失败统一转成 :class:`SeedError`。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SeedError(f"无法读取 {path}: {exc}") from None
    except UnicodeError as exc:
        raise SeedError(f"{path} 不是 UTF-8: {exc}") from None
    except ValueError as exc:
        raise SeedError(f"{path} 不是合法 JSON: {exc}") from None


def _text(value: Any, label: str) -> str:
    """校验非空、无控制字符的字符串。"""
    if not isinstance(value, str) or not value.strip():
        raise SeedError(f"{label} 必须是非空字符串")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise SeedError(f"{label} 含控制字符")
    return value


def _count(value: Any, label: str) -> int:
    """校验非负安全整数。"""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise SeedError(f"{label} 必须是非负整数")
    return value


def _sha256(value: Any, label: str) -> str:
    """校验 64 位小写十六进制 SHA-256。"""
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise SeedError(f"{label} 必须是 SHA-256 十六进制摘要")
    return value


def _relative(value: Any, label: str) -> str:
    """校验快照内的 POSIX 相对路径。"""
    if not isinstance(value, str):
        raise SeedError(f"{label} 必须是字符串")
    try:
        normalized = paths.normalize_relative(value)
    except paths.UnsafePath as exc:
        raise SeedError(f"{label} 不合法: {exc}") from None
    if normalized != value:
        raise SeedError(f"{label} 必须使用规范 POSIX 路径: {value!r}")
    return normalized


def _generation(value: Any) -> str:
    """校验快照代际 id（``g`` 加数字）。"""
    text = _text(value, "generation")
    if not (text.startswith("g") and text[1:].isdigit() and len(text) > 1):
        raise SeedError(f"generation 必须是 g 加数字: {text!r}")
    return text


def _generation_number(value: str) -> int | None:
    """取代际 id 的数字部分；旧布局或非法 id 返回 ``None``。"""
    if value.startswith("g") and value[1:].isdigit():
        return int(value[1:])
    return None


def _source(value: Any) -> SourceRef:
    """校验快照的源身份。"""
    if not isinstance(value, Mapping):
        raise SeedError("source 必须是对象")
    return SourceRef(
        asset_version=_text(value.get("asset_version"), "source.asset_version"),
        catalog_hash=_text(value.get("catalog_hash"), "source.catalog_hash"),
    )


def _read_descriptor(seed_root: Path, game: str) -> dict[str, Any]:
    """读取并校验 ``seed.json``，返回规范化后的文件表。

    Args:
        seed_root: 插件快照目录。
        game: 期望的游戏 id。

    Returns:
        dict: ``{game, generation, source, index, entry_count, files, download}``。

    Raises:
        SeedError: 描述缺失、字段非法或文件表越界。
    """
    meta_path = seed_root / SEED_META
    if not meta_path.is_file():
        raise SeedError(f"缺少快照描述: {meta_path}")
    document = _read_json(meta_path)
    if not isinstance(document, Mapping):
        raise SeedError(f"{meta_path} 必须是 JSON 对象")
    if document.get("schema") != SEED_SCHEMA:
        raise SeedError(f"快照 schema 不兼容: {document.get('schema')!r}")
    if document.get("game") != game:
        raise SeedError(
            f"快照 game={document.get('game')!r} 与插件 {game!r} 不一致"
        )
    generation = _generation(document.get("generation"))
    source = _source(document.get("source"))
    index_name = _relative(document.get("index"), "index")
    if index_name != "index.json":
        raise SeedError("快照索引路径必须是 index.json")
    entry_count = _count(document.get("entry_count"), "entry_count")

    raw_files = document.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise SeedError("files 必须是非空数组")
    files: dict[str, dict[str, Any]] = {}
    total = 0
    for position, raw in enumerate(raw_files):
        if not isinstance(raw, Mapping):
            raise SeedError(f"files[{position}] 必须是对象")
        relative = _relative(raw.get("path"), f"files[{position}].path")
        if relative in files:
            raise SeedError(f"files 路径重复: {relative}")
        if relative != index_name and not relative.startswith(_ALLOWED_PREFIXES):
            raise SeedError(
                "快照只允许 index.json、derived/**、assets/**、story/**、"
                f"native-ui/** 与 catalog/**，收到 {relative!r}"
            )
        size = _count(raw.get("bytes"), f"files[{position}].bytes")
        if size > MAX_SEED_FILE_BYTES:
            raise SeedError(f"快照单文件超过 {MAX_SEED_FILE_BYTES} 字节: {relative}")
        total += size
        if total > MAX_SEED_BYTES:
            raise SeedError(f"快照总大小超过 {MAX_SEED_BYTES} 字节")
        files[relative] = {
            "bytes": size,
            "sha256": _sha256(raw.get("sha256"), f"files[{position}].sha256"),
        }
    if index_name not in files:
        raise SeedError("files 必须包含 index.json")

    download: dict[str, Any] | None = None
    raw_download = document.get("download")
    if raw_download is not None:
        if not isinstance(raw_download, Mapping):
            raise SeedError("download 必须是对象或省略")
        download_path = _relative(raw_download.get("path"), "download.path")
        if not download_path.startswith("download/"):
            raise SeedError("download.path 必须位于 download/")
        if download_path in files:
            raise SeedError("download.path 不能与观看层文件表重复")
        encoding = raw_download.get("encoding", "identity")
        if encoding not in {"identity", "gzip"}:
            raise SeedError("download.encoding 必须是 identity 或 gzip")
        size = _count(raw_download.get("bytes"), "download.bytes")
        if size > MAX_SEED_FILE_BYTES:
            raise SeedError(f"快照下载清单超过 {MAX_SEED_FILE_BYTES} 字节")
        download = {
            "path": download_path,
            "bytes": size,
            "sha256": _sha256(raw_download.get("sha256"), "download.sha256"),
            "encoding": encoding,
        }
        total += size
        if total > MAX_SEED_BYTES:
            raise SeedError(f"快照总大小超过 {MAX_SEED_BYTES} 字节")

    catalogs: list[dict[str, Any]] = []
    raw_catalogs = document.get("catalogs", [])
    if raw_catalogs is not None:
        if not isinstance(raw_catalogs, list):
            raise SeedError("catalogs 必须是数组或省略")
        names: set[str] = set()
        for position, raw in enumerate(raw_catalogs):
            if not isinstance(raw, Mapping):
                raise SeedError(f"catalogs[{position}] 必须是对象")
            relative = _relative(raw.get("path"), f"catalogs[{position}].path")
            if not relative.startswith("catalog/"):
                raise SeedError(f"catalogs[{position}].path 必须位于 catalog/")
            if relative not in files:
                raise SeedError(f"catalog 文件未登记在 files 中: {relative}")
            name = _text(raw.get("name"), f"catalogs[{position}].name")
            if Path(name).name != name or name in {".", ".."}:
                raise SeedError(f"catalogs[{position}].name 不是安全文件名: {name!r}")
            if name in names:
                raise SeedError(f"catalogs 文件名重复: {name}")
            encoding = raw.get("encoding", "identity")
            if encoding not in {"identity", "gzip"}:
                raise SeedError("catalogs[].encoding 必须是 identity 或 gzip")
            size = _count(raw.get("bytes"), f"catalogs[{position}].bytes")
            digest = _sha256(raw.get("sha256"), f"catalogs[{position}].sha256")
            record = files[relative]
            if record["bytes"] != size or record["sha256"] != digest:
                raise SeedError(f"catalog 记录与 files 不一致: {relative}")
            catalogs.append({
                "path": relative,
                "name": name,
                "bytes": size,
                "sha256": digest,
                "encoding": encoding,
            })
            names.add(name)

    return {
        "game": game,
        "generation": generation,
        "source": source,
        "index": index_name,
        "entry_count": entry_count,
        "files": files,
        "download": download,
        "catalogs": catalogs,
    }


def _check_tree(seed_root: Path) -> None:
    """拒绝快照目录中的链接与非常规文件，避免复制时越界。"""
    if not seed_root.is_dir():
        raise SeedError(f"快照目录不存在: {seed_root}")
    for path in seed_root.rglob("*"):
        if path.is_symlink():
            raise SeedError(f"快照不能包含链接: {path}")
        if not path.is_file() and not path.is_dir():
            raise SeedError(f"快照包含非常规文件: {path}")


def _copy_verified(source: Path, target: Path, size: int, digest: str) -> None:
    """按记录字节数与 SHA-256 复制一个文件，目标先写 ``.part`` 再替换。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + f".part-{uuid.uuid4().hex}")
    hasher = hashlib.sha256()
    written = 0
    try:
        with source.open("rb") as reader, temp.open("wb") as writer:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > size:
                    raise SeedError(f"快照文件比记录更大: {source}")
                hasher.update(chunk)
                writer.write(chunk)
        if written != size:
            raise SeedError(f"快照文件字节数不符: {source}（记录 {size}，实际 {written}）")
        actual = hasher.hexdigest()
        if actual != digest:
            raise SeedError(f"快照文件 SHA-256 不符: {source}")
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


def _merge_tree(staging: Path, game_root: Path) -> int:
    """把暂存目录中的普通文件移动到游戏树，返回复制字节数。"""
    total = 0
    for source in sorted(staging.rglob("*")):
        if not source.is_file():
            continue
        relative = source.relative_to(staging)
        target = game_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.is_dir():
            raise SeedError(f"快照目标与目录冲突: {target}")
        os.replace(source, target)
        total += source.stat().st_size if source.exists() else target.stat().st_size
    return total


def _validate_index(
    document: Mapping[str, Any],
    *,
    game: str,
    generation: str,
    source: SourceRef,
    entry_count: int,
    seeded_paths: set[str],
) -> GenerationIndex:
    """解析并校验快照索引与文件表的对应关系。"""
    try:
        index = GenerationIndex.from_dict(document)
    except (ValueError, TypeError, KeyError) as exc:
        raise SeedError(f"快照索引字段不合法: {exc}") from None
    if (index.schema, index.game, index.generation) != (SCHEMA, game, generation):
        raise SeedError(
            "快照索引身份不一致: "
            f"{(index.schema, index.game, index.generation)!r} != "
            f"{(SCHEMA, game, generation)!r}"
        )
    if index.source != source:
        raise SeedError("快照索引 source 与 seed.json 不一致")
    if len(index.entries) != entry_count:
        raise SeedError(
            f"快照条目数不符: seed.json 记录 {entry_count}，索引实际 {len(index.entries)}"
        )
    seen: set[str] = set()
    for entry in index.entries:
        if entry.key in seen:
            raise SeedError(f"快照索引 key 重复: {entry.key!r}")
        seen.add(entry.key)
        if entry.complete and not entry.files:
            raise SeedError(f"快照条目声明 complete=true 却没有文件: {entry.key}")
        for item in entry.files:
            if item.path not in seeded_paths:
                raise SeedError(
                    f"快照索引引用了未随包文件: {item.path}（条目 {entry.key}）"
                )
    return index


def _publish_download_index(
    seed_root: Path,
    download: Mapping[str, Any],
    index_path: Path,
    *,
    game: str,
    source: SourceRef,
) -> tuple[bool, str | None]:
    """把快照内的官方下载清单写入缓存；已有清单时保留。

    Returns:
        tuple[bool, str | None]: 是否写入，以及非阻断的问题说明。
    """
    if index_path.is_file():
        return False, None
    try:
        raw = (seed_root / download["path"]).read_bytes()
        if len(raw) != download["bytes"]:
            raise SeedError("下载清单字节数与记录不符")
        if hashlib.sha256(raw).hexdigest() != download["sha256"]:
            raise SeedError("下载清单 SHA-256 与记录不符")
        if download["encoding"] == "gzip":
            raw = gzip.decompress(raw)
        document = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeError, gzip.BadGzipFile, SeedError) as exc:
        return False, f"下载清单未发布: {exc}"
    if not isinstance(document, dict):
        return False, "下载清单未发布: 不是 JSON 对象"
    if document.get("game") not in (None, game):
        return False, "下载清单未发布: game 不一致"
    version = document.get("source_asset_version", document.get("asset_version"))
    if isinstance(version, str) and version and version != source.asset_version:
        return False, "下载清单未发布: 资源版本与快照不一致"
    catalog_hash = document.get("catalog_hash")
    if isinstance(catalog_hash, str) and catalog_hash and catalog_hash != source.catalog_hash:
        return False, "下载清单未发布: catalog 哈希与快照不一致"
    try:
        index_path.parent.mkdir(parents=True, exist_ok=True)
        temp = index_path.with_name(index_path.name + f".part-{uuid.uuid4().hex}")
        temp.write_bytes(raw)
        os.replace(temp, index_path)
    except OSError as exc:
        return False, f"下载清单未发布: {exc}"
    return True, None


def _publish_catalogs(
    seed_root: Path,
    catalogs: list[dict[str, Any]],
    cache_root: str | os.PathLike[str] | None,
) -> tuple[int, list[str]]:
    """把快照携带的 catalog 解压到下载缓存根。

    已有同名文件且内容一致时跳过；内容不一致时覆盖，因为文件名就是清单
    期望的 catalog 身份，旧文件留着会让按需下载读到错误的目录。

    Returns:
        tuple[int, list[str]]: 写入数与不阻断的问题说明。
    """
    if not catalogs:
        return 0, []
    if cache_root is None:
        return 0, ["未提供 catalog 缓存路径，按需下载前需要先刷新下载清单"]
    target_root = Path(cache_root) / "catalog"
    published = 0
    warnings: list[str] = []
    for catalog in catalogs:
        source = seed_root / catalog["path"]
        try:
            payload = source.read_bytes()
            if len(payload) != catalog["bytes"]:
                raise SeedError("catalog 字节数与记录不符")
            if hashlib.sha256(payload).hexdigest() != catalog["sha256"]:
                raise SeedError("catalog SHA-256 与记录不符")
            if catalog["encoding"] == "gzip":
                payload = gzip.decompress(payload)
        except (OSError, ValueError, gzip.BadGzipFile, SeedError) as exc:
            warnings.append(f"catalog {catalog['name']} 未发布: {exc}")
            continue
        target = target_root / catalog["name"]
        try:
            if target.is_file():
                existing = target.read_bytes()
                if (
                    len(existing) == len(payload)
                    and hashlib.sha256(existing).digest()
                    == hashlib.sha256(payload).digest()
                ):
                    continue
            target_root.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + f".part-{uuid.uuid4().hex}")
            try:
                temp.write_bytes(payload)
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
        except OSError as exc:
            warnings.append(f"catalog {catalog['name']} 未发布: {exc}")
            continue
        published += 1
    return published, warnings


def publish_seed(
    library_root: str | os.PathLike[str],
    game: str,
    seed_root: str | os.PathLike[str],
    *,
    download_index_path: str | os.PathLike[str] | None = None,
    catalog_cache_path: str | os.PathLike[str] | None = None,
) -> SeedResult:
    """把一个插件快照发布成当前游戏的元数据代际。

    已有真实代际时绝不覆盖。已有元数据快照时按代际新旧比较：自带快照的
    代际数字更大才替换，本地快照更新时原样保留；代际相同时按 ``seed.json``
    摘要判断是否需要重发修正内容。发布成功后清单条目带 ``metadata=true``、
    ``complete=false``，应用列表与更新中心据此区分「有目录」与「素材已下载」。

    Args:
        library_root: 库根目录。
        game: 游戏 id。
        seed_root: 插件包内的 ``seed/`` 目录。
        download_index_path: 官方下载清单缓存路径；``None`` 时不发布清单。
        catalog_cache_path: 某游戏的 catalog 缓存根；快照携带的 catalog 会解压到
            其下 ``catalog/``。``None`` 时不发布 catalog 并给出警告。

    Returns:
        SeedResult: 发布状态与统计。

    Raises:
        SeedError: 快照描述、文件或索引不合法。
        OSError: 库目录不可写。
        IncompatibleLibrary: 既有 ``manifest.json`` 的 schema 不兼容。
    """
    library = Path(library_root)
    seeds = Path(seed_root)
    with _PUBLISH_LOCK:
        _check_tree(seeds)
        descriptor = _read_descriptor(seeds, game)
        catalog_paths = {item["path"] for item in descriptor["catalogs"]}
        published_catalogs, catalog_warnings = _publish_catalogs(
            seeds,
            descriptor["catalogs"],
            catalog_cache_path,
        )

        generation = descriptor["generation"]
        source = descriptor["source"]
        files = descriptor["files"]

        current = library_manifest.read_manifest(library)
        existing = None
        if current is not None:
            existing = next((entry for entry in current.games if entry.id == game), None)
        # 已有真实代际时绝不覆盖。元数据快照之间按代际新旧比较：插件升级带来
        # 的新快照可以刷新旧快照，本地更新的快照保持原样；代际相同时按 seed.json
        # 摘要判断是否需要重发修正内容。
        refresh = False
        if existing is not None and existing.metadata is True:
            local_number = _generation_number(existing.generation)
            seed_number = _generation_number(generation)
            if existing.generation == generation or (
                local_number is not None
                and seed_number is not None
                and seed_number > local_number
            ):
                refresh = True
        digest = hashlib.sha256((seeds / SEED_META).read_bytes()).hexdigest()
        if existing is not None and not refresh:
            return SeedResult(
                "existing",
                game,
                warnings=tuple(catalog_warnings),
                catalogs=published_catalogs,
                reason="该游戏已有激活代际",
            )
        marker_path = library / game / SEED_MARKER
        if refresh and marker_path.is_file():
            try:
                published_marker = marker_path.read_text(encoding="ascii").strip()
            except (OSError, UnicodeError):
                published_marker = ""
            if published_marker == digest:
                return SeedResult(
                    "existing",
                    game,
                    generation=generation,
                    entries=descriptor["entry_count"],
                    warnings=tuple(catalog_warnings),
                    catalogs=published_catalogs,
                    reason="该元数据快照已是最新",
                )

        index_document = _read_json(seeds / descriptor["index"])
        if not isinstance(index_document, Mapping):
            raise SeedError("快照索引必须是 JSON 对象")
        seeded_paths = set(files) - {descriptor["index"]} - catalog_paths
        index = _validate_index(
            index_document,
            game=game,
            generation=generation,
            source=source,
            entry_count=descriptor["entry_count"],
            seeded_paths=seeded_paths,
        )

        game_root = library / game
        staging = game_root / f".seed-{uuid.uuid4().hex}"
        try:
            for relative, meta in files.items():
                if relative in catalog_paths:
                    continue
                source_path = seeds / relative
                if not source_path.is_file():
                    raise SeedError(f"快照文件不存在: {source_path}")
                if relative == descriptor["index"]:
                    target_relative = f"index/{generation}.json"
                else:
                    target_relative = relative
                _copy_verified(
                    source_path,
                    staging.joinpath(*target_relative.split("/")),
                    meta["bytes"],
                    meta["sha256"],
                )
            _merge_tree(staging, game_root)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        index_relative = f"{game}/index/{generation}.json"
        # 文件刚按记录哈希复制并核对过，提交时复用同一份已校验索引，避免再把
        # 几十万条目的 TSKX 索引完整解析一遍。
        library_manifest.commit(
            library,
            game,
            generation=generation,
            index_path=index_relative,
            index=index,
            disk_index=index,
            metadata=True,
        )

        warnings: list[str] = list(catalog_warnings)
        if descriptor["download"] is not None:
            if download_index_path is None:
                warnings.append("未提供官方下载清单缓存路径，按需下载前需要先刷新清单")
            else:
                published, warning = _publish_download_index(
                    seeds,
                    descriptor["download"],
                    Path(download_index_path),
                    game=game,
                    source=source,
                )
                if warning:
                    warnings.append(warning)
                elif not published:
                    warnings.append("已有官方下载清单，保留现有版本")

        try:
            fsutil.atomic_write_text(
                marker_path, digest + "\n", encoding="ascii", newline="\n"
            )
        except OSError as exc:
            warnings.append(f"快照发布标记未写入，下次启动会重新发布: {exc}")

        total = sum(
            meta["bytes"]
            for relative, meta in files.items()
            if relative not in catalog_paths
        )
        return SeedResult(
            "published",
            game,
            generation=generation,
            entries=len(index.entries),
            bytes=total,
            warnings=tuple(warnings),
            catalogs=published_catalogs,
        )
