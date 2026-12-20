"""按游戏把已导出的 LioVault 资源包合并到本地资源库。

包读取、路径安全、复制、代际发布与观看层写入是共用部分；扫描、选择与派生目录
重建由各插件通过 ``import_load`` / ``import_scan`` / ``import_select`` /
``import_derive`` 能力提供，主程序不再按游戏 id 分派。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from collector.pipeline import Cancelled, ProgressEvent
from collector.pipeline.overlay import _retarget_view_overlay
from core.library import schema, view_index
from core.library.import_profile import (
    ImportProfile,
    profile_for,
    validate_import_selection,
)
from core.library.layout import active_index_path, derived_file_path
from core.library.locks import game_collection_lock
from core.library.manifest import generation_id_next, read_manifest
from core.library.paths import normalize_relative
from core.library.schema import GenerationIndex, IndexEntry
from core.library.writer import GenerationWriter
from core.module import optional_capability
from tools.import_common import (
    PackageError,
    _hash_package_member,
    load_index,
    read_overlay_entries,
    read_package_view_entries,
    recover_entries_from_files,
    validate_catalog_identity,
    with_overlay_entries,
)
from tools.import_common import (
    PackageReader as _PackageReader,
)
from tools.import_common import (
    cache_local_derived_manifest as _cache_local_derived_manifest,
)
from tools.import_common import (
    json_document as _json_document,
)
from tools.import_common import (
    local_derived_cache as _local_derived_cache,
)
from tools.import_common import (
    local_derived_exists as _local_derived_exists,
)
from tools.import_common import (
    merge_entries as _merge_entries,
)
from tools.import_common import (
    reidentify_derived as _reidentify_derived,
)
from tools.import_common import (
    source_is_empty as _source_is_empty,
)

__all__ = ["PackageError", "run_import_task", "scan_package"]

_CHUNK_SIZE = 1024 * 1024


def _required_capability(module: Any, name: str, game: str) -> Callable:
    """读取导入流程必需的能力；缺失时给出可读错误。"""
    value = optional_capability(module, name)
    if not callable(value):
        raise PackageError(f"游戏 {game!r} 的插件未提供 {name} 能力")
    return value


def _load_package(
    reader: _PackageReader, game: str
) -> tuple[GenerationIndex, dict[str, Any] | None]:
    """读取包内索引；声明了 ``catalog`` 的插件一并读取并核验身份。"""
    index = load_index(reader, game)
    relative = reader.derived.get("catalog")
    if relative is None:
        return index, None
    catalog = _json_document(reader, relative, "derived/catalog.json")
    validate_catalog_identity(catalog, index)
    return index, catalog


def _load_package_with_overlay(
    reader: _PackageReader,
    game: str,
    module: Any,
    library_root: Path,
    *,
    local_index: GenerationIndex | None = None,
    local_catalog: dict[str, Any] | None = None,
) -> tuple[GenerationIndex, dict[str, Any] | None, list[str]]:
    """读取包内索引,并把增量观看清单的条目并进索引。

    按需下载的素材只写在 ``derived/view/overlay.json``,不在代际索引里。只导入
    索引和素材会让这些条目留在旧库,新库的观看层随即把它们当成未下载。

    包里没有代际索引时(旧库只拷了资源文件),按文件清单还原条目:先用本机
    活动索引和包内观看清单的文件表精确归属,余下的交给插件的
    ``import_infer_entries`` 按命名规则推断。没有本机代际就无法确定来源身份,
    此时拒绝导入。

    Args:
        reader: 已定位包根的资源包读取器。
        game: 游戏 id。
        module: 游戏模块,用于可选的文件推断能力。
        library_root: 本机库根,读取活动索引。
        local_index: 已读取的本机活动索引;省略时现读。
        local_catalog: 已读取的本机 catalog;省略时随索引一起读。

    Returns:
        tuple: (合并后的索引, catalog 或 ``None``, 警告列表)。
    """
    if not reader.index_path:
        if local_index is None and local_catalog is None:
            local_index, local_catalog = _local_index_and_catalog(library_root, game)
        return _infer_package_index(
            reader, game, module, local_index, local_catalog, library_root
        )
    index, catalog = _load_package(reader, game)
    overlay, warnings = read_overlay_entries(reader, game, index.generation)
    return with_overlay_entries(index, overlay), catalog, warnings


def _infer_package_index(
    reader: _PackageReader,
    game: str,
    module: Any,
    local_index: GenerationIndex | None,
    local_catalog: dict[str, Any] | None,
    library_root: Path,
) -> tuple[GenerationIndex, dict[str, Any] | None, list[str]]:
    """为没有索引的旧资源包还原一份可导入的索引。"""
    if local_index is None:
        raise PackageError(
            "资源包没有代际索引，且本机没有这个游戏的活动代际，无法确定来源身份"
        )
    generation = local_index.generation
    warnings: list[str] = []
    extra_lists: list[list[Any]] = []
    try:
        overlay_rows, overlay_warnings = read_overlay_entries(reader, game, generation)
    except PackageError as exc:
        warnings.append(f"增量观看清单无法读取，已忽略: {exc}")
    else:
        extra_lists.append(overlay_rows)
        warnings.extend(overlay_warnings)
    extra_lists.append(read_package_view_entries(reader))
    entries, unmatched = recover_entries_from_files(reader, local_index, extra_lists)
    index = GenerationIndex(
        schema.SCHEMA,
        game,
        generation,
        local_index.source,
        entries,
    )
    infer = optional_capability(module, "import_infer_entries")
    if unmatched:
        if callable(infer):
            local_reader = optional_capability(module, "import_local_docs")
            local_docs = (
                local_reader(library_root, game) if callable(local_reader) else None
            )
            inventory = []
            for relative in unmatched:
                size, digest = _hash_package_member(reader, relative)
                inventory.append({"path": relative, "bytes": size, "sha256": digest})
            inferred, infer_warnings = infer(
                reader, inventory, local_index, local_docs
            )
            index = with_overlay_entries(index, list(inferred))
            warnings.extend(infer_warnings)
        else:
            warnings.append(f"{len(unmatched)} 个文件无法归属到条目，已跳过")
    return index, local_catalog, warnings


def _local_version(library_root, game: str) -> str:
    """读取本地清单里该游戏的资源版本；未安装时为空串。"""
    try:
        local_manifest = read_manifest(library_root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise PackageError(f"本地资源库清单无法读取: {exc}") from exc
    if local_manifest is None:
        return ""
    local_game = next((item for item in local_manifest.games if item.id == game), None)
    return local_game.source_asset_version if local_game is not None else ""


def scan_package(
    library_root,
    game,
    package_path,
    *,
    module: Any,
) -> dict:
    """只读扫描资源包，返回供本机导入向导展示的概要。

    Args:
        library_root: 本地库根目录。
        game: 游戏 id。
        package_path: ZIP 或解压目录路径。
        module: 已注册的游戏模块，用于读取导入契约与扫描能力。
    """
    profile = profile_for(game, module)
    if profile is None:
        raise PackageError(f"游戏 {game!r} 不支持资源包导入")
    with _PackageReader(package_path) as reader:
        reader.locate(dict(profile.package_files), require_index=False)
        index, catalog, overlay_warnings = _load_package_with_overlay(
            reader, game, module, Path(library_root)
        )
        load_docs = _required_capability(module, "import_load", game)
        scan = _required_capability(module, "import_scan", game)
        docs = load_docs(reader, index, catalog)
        body = scan(reader, index, docs)
        if not isinstance(body, dict):
            raise PackageError(f"游戏 {game!r} 的 import_scan 返回值必须是对象")
        if overlay_warnings:
            warnings = body.get("warnings")
            body["warnings"] = [
                *(warnings if isinstance(warnings, list) else []),
                *overlay_warnings,
            ]
        source = index.source.to_dict()
        local_version = _local_version(library_root, game)
        return {
            "ok": True,
            "game": game,
            "path": str(reader.path),
            "kind": reader.kind,
            "generation": index.generation,
            "source": source,
            "entryCount": len(index.entries),
            **body,
            "localVersion": local_version,
            "sameVersion": bool(local_version) and local_version == source["asset_version"],
        }


def _validate_payload(
    payload: Any,
    module: Any,
) -> tuple[
    ImportProfile,
    Path,
    list[tuple[str, list[str]]],
    list[str],
    bool,
    bool,
]:
    """校验导入任务 payload，并按游戏契约归一化选择。"""
    if not isinstance(payload, dict):
        raise PackageError("导入任务 payload 必须是 JSON 对象")
    if payload.get("action") != "import":
        raise PackageError("action 必须是 import")
    game = payload.get("game")
    profile = profile_for(game, module)
    if profile is None:
        raise PackageError(f"游戏 {game!r} 不支持资源包导入")
    package_path = payload.get("package_path")
    if not isinstance(package_path, str) or not package_path:
        raise PackageError("package_path 必须是非空绝对路径")
    try:
        selection = validate_import_selection(
            payload.get("import_selection"), profile
        )
    except ValueError as exc:
        raise PackageError(str(exc)) from exc
    selected = [
        (item["id"], item["categories"]) for item in selection["characters"]
    ]
    delete_package = payload.get("delete_package")
    if not isinstance(delete_package, bool):
        raise PackageError("delete_package 必须是布尔值")
    return (
        profile,
        Path(package_path),
        selected,
        selection["story_groups"],
        selection["ui"],
        delete_package,
    )


def _local_index_and_catalog(
    library_root: Path, game: str
) -> tuple[GenerationIndex | None, dict[str, Any] | None]:
    try:
        manifest = read_manifest(library_root)
        _cache_local_derived_manifest(library_root, game, manifest)
        if manifest is None:
            return None, None
        active = next((item for item in manifest.games if item.id == game), None)
        if active is None:
            return None, None
        path = active_index_path(library_root, game, manifest=manifest)
        raw = json.loads(path.read_text(encoding="utf-8"))
        index = GenerationIndex.from_dict(raw)
        if index.game != game:
            raise PackageError("本地激活索引游戏身份不匹配")
        catalog_path = derived_file_path(library_root, game, "catalog.json", manifest=manifest)
        catalog = None
        if catalog_path.is_file():
            parsed = json.loads(catalog_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                catalog = parsed
        return index, catalog
    except PackageError:
        raise
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise PackageError(f"本地激活索引或 catalog 无法读取: {exc}") from exc


def _entry_files(entries: list[IndexEntry]) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for entry in entries:
        for item in entry.files:
            try:
                relative = normalize_relative(item.path)
            except (TypeError, ValueError) as exc:
                raise PackageError(f"索引文件路径不安全: {item.path!r}") from exc
            if (
                isinstance(item.bytes, bool)
                or not isinstance(item.bytes, int)
                or item.bytes < 0
                or not isinstance(item.sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)
            ):
                raise PackageError(f"索引文件摘要或字节数无效: {relative}")
            previous = files.get(relative)
            if previous is not None and (previous.bytes, previous.sha256) != (item.bytes, item.sha256):
                raise PackageError(f"索引对同一路径记录了冲突内容: {relative}")
            files[relative] = item
    return files


#: 内容寻址资产路径 ``assets/<kind>/<sha8>/<原名>``:内容变则路径变。
_ASSET_PATH_RE = re.compile(r"assets/[^/]+/[0-9a-f]{8}/[^/]+")


def _is_content_addressed(relative: str) -> bool:
    """判断相对路径是否为内容寻址资产(同路径不可能装不同内容)。"""
    return _ASSET_PATH_RE.fullmatch(relative) is not None


def _matches_file(path: Path, size: int, digest: str) -> bool:
    """磁盘文件是否与索引记录的字节数和摘要一致;读不了按不一致处理。"""
    try:
        if path.stat().st_size != size:
            return False
        actual_size, actual_digest = _hash_file(path)
    except OSError:
        return False
    return actual_size == size and actual_digest == digest


def _drop_conflicting_entries(
    game_root: Path, entries: list[IndexEntry]
) -> tuple[list[IndexEntry], list[str]]:
    """丢掉引用了「活树里已存在但内容不同」的固定路径文件的条目。

    活树文件同时被当前代际索引引用,直接覆盖会改写旧代际的字节,所以冲突条目
    整条跳过并保留本地版本。内容寻址路径内容变则路径变,不做检查。同一路径
    只读一次磁盘。

    Args:
        game_root: 游戏活树根目录。
        entries: 包内选中的条目。

    Returns:
        tuple: (保留的条目, 冲突的相对路径,按首次出现排序)。
    """
    outcomes: dict[str, bool] = {}
    conflicts: list[str] = []
    kept: list[IndexEntry] = []
    for entry in entries:
        conflicting = False
        for item in entry.files:
            relative = normalize_relative(item.path)
            if _is_content_addressed(relative):
                continue
            matched = outcomes.get(relative)
            if matched is None:
                target = game_root.joinpath(*relative.split("/"))
                matched = not target.exists() or _matches_file(
                    target, item.bytes, item.sha256
                )
                outcomes[relative] = matched
            if not matched:
                conflicting = True
                if relative not in conflicts:
                    conflicts.append(relative)
        if not conflicting:
            kept.append(entry)
    return kept, conflicts


def _assert_safe_target(root: Path, target: Path) -> None:
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise PackageError(f"导入目标越出游戏目录: {target}") from exc
    cursor = root
    if cursor.is_symlink():
        raise PackageError(f"游戏目录不能是符号链接: {cursor}")
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise PackageError(f"导入目标路径不能经过符号链接: {cursor}")
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise PackageError(f"导入目标越出游戏目录: {target}") from exc


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while True:
            block = stream.read(_CHUNK_SIZE)
            if not block:
                break
            size += len(block)
            digest.update(block)
    return size, digest.hexdigest()


def _copy_asset(
    reader: _PackageReader,
    game_root: Path,
    relative: str,
    expected_size: int,
    expected_digest: str,
    should_cancel: Callable[[], bool] | None,
) -> int:
    safe = normalize_relative(relative)
    target = game_root.joinpath(*safe.split("/"))
    game_root.mkdir(parents=True, exist_ok=True)
    _assert_safe_target(game_root, target)
    if target.exists() and not target.is_file():
        raise PackageError(f"资产目标不是普通文件: {target}")
    temporary: Path | None = None
    digest = hashlib.sha256()
    size = 0
    try:
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            _assert_safe_target(game_root, target)
            temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
            output = temporary.open("xb")
        else:
            output = None
        try:
            with reader.open(safe) as source:
                while True:
                    _raise_if_cancelled(should_cancel)
                    block = source.read(_CHUNK_SIZE)
                    if not block:
                        break
                    size += len(block)
                    digest.update(block)
                    if output is not None:
                        output.write(block)
            if output is not None:
                output.flush()
                os.fsync(output.fileno())
        finally:
            if output is not None:
                output.close()
        actual_digest = digest.hexdigest()
        if size != expected_size or actual_digest != expected_digest:
            raise PackageError(f"资源包文件大小或 SHA-256 与索引不符: {safe}")
        if target.exists():
            existing_size, existing_digest = _hash_file(target)
            if (existing_size, existing_digest) != (expected_size, expected_digest):
                raise PackageError(f"目标路径已存在但内容不同，拒绝覆盖: {safe}")
        else:
            _raise_if_cancelled(should_cancel)
            _assert_safe_target(game_root, target)
            assert temporary is not None
            os.replace(temporary, target)
            temporary = None
        _raise_if_cancelled(should_cancel)
        return size
    except PackageError:
        raise
    except Cancelled:
        raise
    except (OSError, ValueError) as exc:
        raise PackageError(f"复制资源失败 {safe}: {exc}") from exc
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


def _raise_if_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise Cancelled("导入已取消")


def _notify_progress(
    on_progress: Callable[[ProgressEvent], None] | None,
    done: int,
    total: int,
    bytes_done: int,
    bytes_total: int,
    message: str,
) -> None:
    if on_progress is None:
        return
    percent = 100.0 if total <= 0 else done / total * 100.0
    on_progress(ProgressEvent(
        phase="import",
        done=done,
        total=total,
        message=message,
        percent=percent,
        bytes_done=bytes_done,
        bytes_total=bytes_total,
    ))


class _ImportProgress:
    """限制逐文件进度通知频率，同时强制保留阶段边界。"""

    def __init__(self, callback: Callable[[ProgressEvent], None] | None) -> None:
        self.callback = callback
        self.last_at = 0.0
        self.last_percent: float | None = None
        self.since_report = 0
        self.stage: str | None = None
        self.started = False

    def notify(
        self,
        done: int,
        total: int,
        bytes_done: int,
        bytes_total: int,
        message: str,
        *,
        stage: str,
        stage_end: bool,
    ) -> None:
        if self.callback is None:
            return
        now = time.monotonic()
        percent = 100.0 if total <= 0 else done / total * 100.0
        self.since_report += 1
        stage_boundary = stage != self.stage
        should_report = (
            not self.started
            or stage_boundary
            or stage_end
            or done >= total
            or self.since_report >= 100
            or now - self.last_at >= 0.5
            or self.last_percent is None
            or percent - self.last_percent >= 1.0
        )
        self.stage = stage
        if not should_report:
            return
        _notify_progress(
            self.callback, done, total, bytes_done, bytes_total, message
        )
        self.started = True
        self.last_at = now
        self.last_percent = percent
        self.since_report = 0


def _run_import_locked(
    *,
    library_root: Path,
    payload: dict,
    module: Any,
    on_progress: Callable[[ProgressEvent], None] | None,
    should_cancel: Callable[[], bool] | None,
) -> tuple[str, bool, Path, list[str]]:
    profile, package_path, selection, story_groups, ui, delete_package = _validate_payload(
        payload, module
    )
    game = profile.game
    import_load = _required_capability(module, "import_load", game)
    import_select = _required_capability(module, "import_select", game)
    import_derive = _required_capability(module, "import_derive", game)
    with _PackageReader(package_path) as reader:
        reader.locate(dict(profile.package_files), require_index=False)
        local_index, local_catalog = _local_index_and_catalog(library_root, game)
        package_index, package_catalog, overlay_warnings = _load_package_with_overlay(
            reader, game, module, library_root,
            local_index=local_index, local_catalog=local_catalog,
        )
        if _source_is_empty(package_index.source):
            raise PackageError("资源包索引 source 为空，无法建立新代际")
        package_docs = import_load(reader, package_index, package_catalog)
        local_reader = optional_capability(module, "import_local_docs")
        local_docs = (
            local_reader(library_root, game)
            if callable(local_reader)
            else local_catalog
        )
        selected_entries, derived_sources, missing_optional, extra_warnings = import_select(
            reader, package_index, package_docs, selection, story_groups, ui
        )
        if not selected_entries:
            raise PackageError("没有选中任何索引条目")
        selected_files = _entry_files(selected_entries)
        # 固定路径文件已存在且内容不同:整条跳过,保留本地版本。活树文件同时
        # 被当前代际引用,覆盖会改写旧代际的字节,不能让整个导入因此失败。
        selected_entries, conflicts = _drop_conflicting_entries(
            library_root / game, selected_entries
        )
        if not selected_entries:
            preview = "，".join(conflicts[:5])
            more = f"，另有 {len(conflicts) - 5} 个" if len(conflicts) > 5 else ""
            raise PackageError(f"选中的文件都已存在且内容不同，无法导入: {preview}{more}")
        selected_files = _entry_files(selected_entries)
        generation = generation_id_next(library_root, game)
        final_entries = _merge_entries(local_index, selected_entries)
        source = package_index.source
        staged_paths = set(derived_sources)
        warnings = list(dict.fromkeys(
            overlay_warnings
            + list(extra_warnings)
            + [f"跳过冲突文件: {path}" for path in conflicts]
            + [
                f"缺少可选派生文件: {path.removeprefix('derived/')}"
                for path in missing_optional
                if not _local_derived_exists(library_root, game, path)
            ]
        ))
        for relative in sorted(derived_sources):
            derived_sources[relative] = _reidentify_derived(
                relative, derived_sources[relative], game, generation, source
            )
        final_index = GenerationIndex(
            schema=schema.SCHEMA,
            game=game,
            generation=generation,
            source=source,
            entries=final_entries,
        )
        generated = import_derive(
            final_index,
            package_docs,
            local_index,
            local_docs,
            selection,
            staged_paths,
            library_root,
            generation,
            source,
        )
        if not isinstance(generated, dict):
            raise PackageError(f"游戏 {game!r} 的 import_derive 返回值必须是对象")
        for relative, payload_bytes in generated.items():
            derived_sources[relative] = _reidentify_derived(
                relative, payload_bytes, game, generation, source
            )
        derived_payloads = dict(derived_sources)
        staged_paths.update(generated)

        planned_shards = (
            view_index.encode_shards(view_index.build_shards(
                final_entries,
                game=game,
                generation=generation,
                asset_version=source.asset_version,
            ))
            if profile.view_shards
            else []
        )
        total = len(selected_files) + len(derived_payloads) + len(planned_shards)
        bytes_total = sum(item.bytes for item in selected_files.values())
        bytes_total += sum(len(data) for data in derived_payloads.values())
        bytes_total += sum(len(data) for _relative, data in planned_shards)
        done = 0
        bytes_done = 0
        progress = _ImportProgress(on_progress)
        writer: GenerationWriter | None = None
        try:
            writer = GenerationWriter(library_root, game, generation)
            game_root = library_root / game
            asset_files = sorted(selected_files.items())
            for position, (relative, item) in enumerate(asset_files):
                _raise_if_cancelled(should_cancel)
                copied = _copy_asset(
                    reader, game_root, relative, item.bytes, item.sha256, should_cancel
                )
                done += 1
                bytes_done += copied
                progress.notify(
                    done, total, bytes_done, bytes_total, f"导入资产: {relative}",
                    stage="assets", stage_end=position == len(asset_files) - 1,
                )
            index = writer.write_index(source, final_entries)
            derived_files = sorted(derived_payloads.items())
            for position, (relative, data) in enumerate(derived_files):
                _raise_if_cancelled(should_cancel)
                safe = normalize_relative(relative)
                writer.stage_derived(safe, data, "text")
                _raise_if_cancelled(should_cancel)
                done += 1
                bytes_done += len(data)
                progress.notify(
                    done, total, bytes_done, bytes_total, f"暂存派生文件: {safe}",
                    stage="derived", stage_end=position == len(derived_files) - 1,
                )
            if planned_shards:
                actual_shards = writer.add_view_shards(index)
                if len(actual_shards) != len(planned_shards):
                    raise PackageError("观看层分片数量与进度计划不一致")
                for position, (file, (_relative, data)) in enumerate(
                    zip(actual_shards, planned_shards, strict=False)
                ):
                    if file.bytes != len(data):
                        raise PackageError("观看层分片字节数与进度计划不一致")
                    _raise_if_cancelled(should_cancel)
                    done += 1
                    bytes_done += len(data)
                    progress.notify(
                        done, total, bytes_done, bytes_total,
                        f"生成观看层分片: {file.path}", stage="shards",
                        stage_end=position == len(actual_shards) - 1,
                    )
            _raise_if_cancelled(should_cancel)
            report = writer.verify_staging()
            if not report.ok:
                raise PackageError("导入索引校验失败: " + "; ".join(report.failures[:8]))
            writer.commit(index, report=report)
            writer.materialize_derived()
            # 增量观看清单记的是旧代际号。导入同样发布新代际,不跟过去的话
            # 观看层会整份丢弃它,按需下载的 BGM、语音就会「有概率」消失。
            if local_index is not None:
                _retarget_view_overlay(
                    library_root, game, local_index.generation, generation
                )
            message = "资源包导入发布完成"
            if warnings:
                message += f"；{len(warnings)} 条警告: "
                message += "，".join(warnings[:3])
                if len(warnings) > 3:
                    message += f"，另有 {len(warnings) - 3} 个"
            _notify_progress(on_progress, total, total, bytes_total, bytes_total, message)
            return generation, delete_package and reader.kind == "zip", package_path, warnings
        except Cancelled:
            if writer is not None:
                writer.abort()
            raise
        except PackageError:
            if writer is not None:
                writer.abort()
            raise
        except Exception as exc:
            if writer is not None:
                with contextlib.suppress(Exception):
                    writer.abort()
            raise PackageError(f"资源包导入失败: {exc}") from exc


def run_import_task(
    *,
    library_root,
    payload,
    module,
    on_progress=None,
    should_cancel=None,
) -> str:
    """按插件提供的导入能力把资源包选择导入本地库并发布新代际。"""
    profile, _package_path, _selection, _story_groups, _ui, _delete = _validate_payload(
        payload, module
    )
    game = profile.game
    root = Path(library_root)
    result: tuple[str, bool, Path, list[str]] | None = None
    try:
        with game_collection_lock(root, game), _local_derived_cache(root, game):
            result = _run_import_locked(
                library_root=root,
                payload=payload,
                module=module,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )
    except Cancelled:
        raise
    except PackageError:
        raise
    except Exception as exc:
        raise PackageError(f"资源包导入失败: {exc}") from exc
    assert result is not None
    generation, should_delete, source_path, _warnings = result
    if should_delete:
        try:
            source_path.unlink()
        except OSError as exc:
            _notify_progress(
                on_progress,
                1,
                1,
                0,
                0,
                f"导入已完成，但删除源 ZIP 失败: {exc}",
            )
    return generation
