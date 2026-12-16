"""采集事务编排:``collect`` 与 ``_collect_unlocked``。"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from collector.download_index import (
    _DOWNLOAD_INDEX_LOCK as _DOWNLOAD_INDEX_LOCK,
)
from collector.download_index import (
    IndexMissing as IndexMissing,
)
from collector.download_index import (
    merge_bundle_measurements as merge_bundle_measurements,
)
from collector.download_index import (
    merge_index_measurements as merge_index_measurements,
)
from collector.pipeline.acquire import acquire_entries
from collector.pipeline.io import (
    _assemble_entries,
    _ensure_unique_keys,
    _refresh_kinds,
    _refresh_roles,
    _reuse_old_entries,
)
from collector.pipeline.model import (
    ExportIncomplete,
    Scope,
    _active_generation,
    _is_full_scope,
    _notify,
    _raise_if_cancelled,
    _read_download_index,
    _resolve_module,
    _select_entries,
    _validate_source_identity,
)
from collector.pipeline.overlay import (
    _retarget_view_overlay,
    _view_overlay_path,
    publish_overlay_patch,
)
from collector.pipeline.prepare import plan_generation
from collector.pipeline.publish import (
    apply_generation_artifacts,
    apply_viewer_ext,
    stage_derived_documents,
)
from collector.unity import ExportResult
from core.library import manifest
from core.library.locks import game_collection_lock
from core.library.presentation import summarize_failures
from core.library.prune import apply_gc, plan_gc
from core.library.report import write_coverage_report
from core.library.schema import SCHEMA, GenerationIndex, IndexEntry, LibraryFile
from core.library.verify import verify_generation
from core.library.writer import GenerationWriter
from core.module import optional_capability
from core.paths import default_report_path


def _collect_unlocked(
    library_root: str | Path,
    game_id: str,
    scope: Scope,
    cdn: str,
    cache_dir: str | Path,
    index_path: str | Path,
    opener=None,
    allow_version_change: bool = False,
    report_path: str | Path | None = None,
    on_progress=None,
    should_cancel=None,
    prune_keep: int = 3,
    download_workers: int = 1,
    module: Any | None = None,
    force_export: bool = False,
    partial_downloads: bool = False,
    overlay: bool = False,
    tolerate_missing: bool = False,
    document: dict[str, Any] | None = None,
) -> GenerationIndex:
    """执行一次范围采集并以事务方式激活一个新代际。

    Args:
        library_root: 本地资源库根目录。
        game_id: 游戏 id。
        scope: 组、段、kind、键前缀、质量层和每段上限。
        cdn: bundle CDN 根地址。
        cache_dir: bundle 缓存目录。
        index_path: 输入下载清单路径。
        opener: 可注入的 urllib opener；默认由 ``fetch_bundle`` 创建直连 opener。
        allow_version_change: 是否允许跨资源版本整代切换。
        report_path: 覆盖报告路径；省略时使用默认路径。
        on_progress: 可选的进度回调（接收 :class:`ProgressEvent`）；只在**真实**
            阶段推进时调用，阶段总项数在阶段开始时确定，没有工作项的阶段不发事件。
        should_cancel: 可选的协作式取消谓词（无参，返回真即请求取消）；流水线在
            **每个下载项前 / 每个导出批次前 / 合并前 / 发布前**各检查一次，命中即
            清掉暂存并抛 :class:`Cancelled`，不产生新代际、不动旧代际与指针。
        prune_keep: 发布成功后保留的旧代际个数(不含激活代际);``0`` 关闭自动清理。
        download_workers: 下载并发数;``1`` 为串行。同名包只取一次,并发不改变采集结果。
        module: 可选的显式模块注入；未提供时仍从正式 ``games/index.json`` 载入。
        force_export: ``True`` 时忽略旧代际复用，强制重新下载并导出选中条目。
        partial_downloads: ``True`` 时允许单个包失败：失败条目沿用旧代际数据，
            其余条目照常发布。仅在已有旧代际且不是整代重建时生效；首次采集
            与全范围重建仍然要求全部成功。
        overlay: ``True`` 时只把本次导出的条目写进增量观看清单，不重建整库
            索引、不发布新代际。按需下载用于把任务耗时压到下载与导出本身；
            要求已有活动代际，且资源版本未漂移。
        tolerate_missing: ``True`` 时，旧代际若**只**因缺文件校验失败，裁掉这
            些记录后继续；混有其它失败仍按坏索引拒绝。用于恢复「索引说已下载、
            文件却不在」的库。

    Returns:
        GenerationIndex: 已发布并激活的新代际索引。

    Raises:
        IndexMissing: 下载清单缺失。
        AssetVersionDriftError: 版本漂移且未显式允许。
        CorruptGenerationError: 同版本合并前旧代际校验失败。
        ExportIncomplete: 可导出资源存在失败。
        Cancelled: ``should_cancel()`` 在任一检查点返回真。

    复杂度:
        时间 O(清单排序 + 下载字节数 + 待导出条目字节数 + 旧代际复制字节数)，
        空间 O(下载包总量 + 当前暂存文件总量)；未变化条目只做一次 ``stat``。
    """
    root = Path(library_root)
    index_file = Path(index_path)
    report_file = Path(report_path) if report_path is not None else default_report_path(game_id)
    doc: dict[str, Any] | None = None
    selected: list[dict[str, Any]] = []
    exports = ExportResult()
    prewritten_files: dict[tuple[str, str], list[LibraryFile]] = {}
    candidate_entries: list[IndexEntry] = []
    generation = ""
    writer: GenerationWriter | None = None
    resolved_module: Any | None = None
    full_rebuild = False
    overlay_published = False
    try:
        doc = document if document is not None else _read_download_index(index_file)
        if not isinstance(doc, dict):
            raise ValueError("下载清单必须是对象")
        if str(doc.get("game", game_id)) != game_id:
            raise ValueError(f"下载清单 game={doc.get('game')!r} 与参数 {game_id!r} 不一致")
        resolved_module = _resolve_module(game_id, module)
        strict_identity = optional_capability(
            resolved_module, "require_complete_source_identity"
        ) is True
        require_full_initial = optional_capability(
            resolved_module, "require_full_initial_scope"
        ) is True
        rebuild_on_source_change = optional_capability(
            resolved_module, "full_rebuild_on_source_change"
        ) is True
        require_derived_identity = optional_capability(
            resolved_module, "require_derived_identity"
        ) is True
        source = _validate_source_identity(doc, strict_identity)
        active = _active_generation(root, game_id)
        generation_plan = plan_generation(
            root, game_id, scope, source, active,
            strict_identity=strict_identity,
            require_full_initial=require_full_initial,
            rebuild_on_source_change=rebuild_on_source_change,
            allow_version_change=allow_version_change,
            verify=verify_generation,
            tolerate_missing=tolerate_missing,
        )
        old = generation_plan.old
        full_rebuild = generation_plan.full_rebuild
        source_changed = generation_plan.source_changed
        if generation_plan.dropped_missing:
            _notify(
                on_progress,
                "select",
                1,
                1,
                f"旧代际有 {generation_plan.dropped_missing} 条资源缺文件，已跳过；本次会重新取回范围内的资源",
            )
        if overlay and old is None:
            raise ValueError("增量观看下载需要已有活动代际;请先安装资源库")
        if overlay and full_rebuild:
            raise ValueError("增量观看下载不能用于整代重建")
        selected = _select_entries(doc["entries"], scope)
        _refresh_roles(selected, resolved_module)
        if full_rebuild and len(selected) != len(doc["entries"]):
            raise ValueError("全范围采集没有覆盖下载清单中的全部条目")
        generation = manifest.generation_id_next(root, game_id)
        writer = GenerationWriter(root, game_id, generation)
        acquisition = acquire_entries(
            index_file=index_file,
            doc=doc,
            selected=selected,
            old=old,
            full_rebuild=full_rebuild,
            force_export=force_export,
            partial_downloads=partial_downloads,
            module=resolved_module,
            cdn=cdn,
            cache_dir=cache_dir,
            opener=opener,
            source=source,
            writer=writer,
            download_workers=download_workers,
            on_progress=on_progress,
            should_cancel=should_cancel,
        )
        selected = acquisition.selected
        to_export = acquisition.to_export
        exports = acquisition.exports
        prewritten_files = acquisition.prewritten_files
        reused_files = acquisition.reused_files
        download_failures = acquisition.download_failures
        if overlay:
            # 官方客户端下载完 bundle 就能直接加载；我们保留文件式观看层，但只
            # 发布本次导出的条目，不再重建 26 万条整库索引和整套派生文档。
            assert old is not None
            overlay_count = publish_overlay_patch(
                root, game_id, old, selected, to_export, exports, writer,
                prewritten_files, resolved_module,
            )
            if overlay_count:
                overlay_published = True
            generation = old.generation
            _notify(
                on_progress, "publish", 1, 1,
                f"已写入增量观看清单:{overlay_count} 条"
                + ("(其余条目沿用基础索引)" if overlay_count else ""),
            )
            return old
        old_entries = _reuse_old_entries(writer, old) if old is not None else []
        candidate_entries = _assemble_entries(
            selected, exports, writer, old_entries,
            prewritten_files=prewritten_files, reused_files=reused_files,
        )
        # classify 是 GameModule 的必选方法；合并进来的旧条目也要按当前分类口径重算 kind。
        assert resolved_module is not None
        candidate_entries = _refresh_kinds(candidate_entries, resolved_module.classify)
        _ensure_unique_keys(candidate_entries)
        if full_rebuild:
            by_key = {entry.key: entry for entry in candidate_entries}
            incomplete = [
                f"{item.get('key')}:{item.get('role')}"
                for item in selected
                if (entry := by_key.get(str(item.get("key")))) is None
                or not entry.complete
                or not entry.files
            ]
            if not selected or incomplete:
                sample = ", ".join(incomplete[:10]) or "清单为空"
                raise ExportIncomplete(
                    "全范围 generation 必须包含非空且完整的全部可导出条目;未完成: " + sample
                )
        candidate_entries = apply_viewer_ext(resolved_module, candidate_entries, writer)
        if callable(getattr(resolved_module, "build_generation_artifacts", None)):
            candidate_index = GenerationIndex(
                SCHEMA, game_id, generation, source, candidate_entries
            )
            story_chapters = sorted({
                str(item.get("key", ""))
                for item in selected
                if str(item.get("kind") or "") == "story" and item.get("key")
            })
            candidate_entries = apply_generation_artifacts(
                resolved_module, candidate_entries, candidate_index, writer, old,
                chapters=story_chapters or None,
            )
        index = writer.write_index(source, candidate_entries)
        # 分片和其他派生文档都写进 .next；清单提交后再整体逐文件物化。
        writer.add_view_shards(index)
        stage_derived_documents(
            resolved_module, index, writer, selected, old,
            full_rebuild, require_derived_identity,
        )
        _notify(
            on_progress,
            "merge",
            1,
            1,
            f"合并完成:{len(candidate_entries)} 条；校验活树文件…",
        )
        # 旧代际已在 plan_generation 里整代校验过；增量发布复用这份结论，
        # 跳过一次整树遍历。首次采集与整代重建仍走整树扫描。
        report = writer.verify_staging(
            trusted_existing=old is not None and not full_rebuild
        )
        if not report.ok:
            raise RuntimeError(
                f"活树发布前快速校验失败: {summarize_failures(report.failures)}"
            )
        # 取消检查点④：发布前（最后一个可退出的时刻；此后写入不可撤销）。
        _raise_if_cancelled(should_cancel)
        writer.commit(index, report=report)
        writer.materialize_derived()
        # 增量观看清单只对写入时的基础代际有效。整代重建或资源版本变化后,
        # 旧增量必须丢弃;普通增量任务发布新索引时则把代际号跟过去。
        overlay_path: Path | None = None
        if old is not None:
            overlay_path = _view_overlay_path(root, game_id)
            if full_rebuild or source_changed or _is_full_scope(scope):
                with contextlib.suppress(OSError):
                    overlay_path.unlink(missing_ok=True)
                overlay_path = None
            else:
                _retarget_view_overlay(root, game_id, old.generation, index.generation)
        partial_note = (
            f"；{len(download_failures)} 个包下载失败，相关条目沿用上一代"
            if download_failures else ""
        )
        _notify(on_progress, "publish", 1, 1, "已发布当前版本" + partial_note)
        # 增量清单里的文件还没进基础索引;有增量时回收会误删它们,先跳过。
        if prune_keep > 0 and (overlay_path is None or not overlay_path.is_file()):
            # 清单提交后按保留索引数回收；回收失败不回滚已提交的索引与资产。
            scanned = writer.scanned_files()
            plan = plan_gc(
                root,
                game_id,
                keep_index=prune_keep,
                active_index=index,
                asset_sizes=scanned,
                # 没有整树扫描结果时，保留索引已在本任务中校验过，按索引差集规划。
                trusted_indexes=scanned is None,
            )
            applied = apply_gc(
                root, plan, lock_held=True, active_index=index, trusted=True
            )
            if applied.indexes:
                _notify(
                    on_progress, "prune", len(applied.indexes), len(plan.indexes),
                    f"已清理 {len(applied.indexes)} 个旧索引",
                )
        completion_message = getattr(resolved_module, "completion_message", None)
        if callable(completion_message):
            message = completion_message()
            if isinstance(message, str) and message.strip():
                _notify(on_progress, "publish", 1, 1, message.strip() + partial_note)
        return index
    except BaseException as error:
        if writer is not None:
            try:
                writer.abort()
            except BaseException as cleanup_error:
                raise RuntimeError(
                    f"采集失败且派生暂存清理失败: {cleanup_error}"
                ) from error
        raise
    finally:
        unknown_sections: list[str] = []
        skipped_keys = 0
        unresolved: set[str] = set()
        if doc is not None:
            if resolved_module is None:
                resolved_module = _resolve_module(game_id, module)
            known_sections = getattr(resolved_module, "known_sections", None)
            known = {value.lower() for value in known_sections()} if callable(known_sections) else set()
            unknown_sections = sorted({
                str(entry.get("section", ""))
                for entry in doc.get("entries", [])
                if str(entry.get("section", "")).lower() not in known
            })
            skipped_keys = int(doc.get("skipped_keys", 0))
            unresolved.update(str(value) for value in doc.get("unresolved_closures", []))
            unresolved.update(
                str(value) for entry in selected for value in entry.get("closure_issues", [])
            )
        role_by_key: dict[str, set[str]] = {}
        for selected_entry in selected:
            role_by_key.setdefault(
                str(selected_entry.get("key")), set()
            ).add(str(selected_entry.get("role", "")))
        roles = [
            role
            for key in exports.not_exportable
            for role in role_by_key.get(key, set())
        ]
        not_playable = [entry.key for entry in candidate_entries if not entry.complete]
        if not overlay_published:
            write_coverage_report(
                report_file, game_id, generation, unknown_sections, roles,
                [*exports.failures, *exports.missing], skipped_keys, not_playable, unresolved,
                dedup=writer.dedup_stats() if writer is not None else None,
                source_mode=(str(doc.get("source_mode")) if doc and doc.get("source_mode") else None),
            )
        staging_parent = root / ".staging"
        if staging_parent.is_dir() and not any(staging_parent.iterdir()):
            staging_parent.rmdir()


def collect(
    library_root: str | Path,
    game_id: str,
    scope: Scope,
    cdn: str,
    cache_dir: str | Path,
    index_path: str | Path,
    opener=None,
    allow_version_change: bool = False,
    report_path: str | Path | None = None,
    on_progress=None,
    should_cancel=None,
    prune_keep: int = 3,
    download_workers: int = 1,
    module: Any | None = None,
    force_export: bool = False,
    partial_downloads: bool = False,
    overlay: bool = False,
    tolerate_missing: bool = False,
    document: dict[str, Any] | None = None,
) -> GenerationIndex:
    """取得该游戏的独占采集锁后执行事务化采集。

    Args:
        library_root: 本地资源库根目录。
        game_id: 游戏 ID。
        scope: 采集范围。
        cdn: bundle CDN 根地址。
        cache_dir: bundle 缓存目录。
        index_path: 输入下载清单路径。
        opener: 可注入的网络 opener。
        allow_version_change: 是否允许资源版本变化。
        report_path: 覆盖报告路径。
        on_progress: 可选进度回调。
        should_cancel: 可选取消谓词。
        prune_keep: 发布后保留的旧版本数。
        download_workers: 下载并发数;``1`` 为串行。
        module: 可选游戏模块。
        force_export: ``True`` 时忽略旧代际复用，重新下载并导出本次选中条目。
        partial_downloads: ``True`` 时允许单个包失败并从旧代际保留相关条目，
            仅供已有资源的增量更新使用。
        overlay: ``True`` 时只写增量观看清单，不发布新代际。
        tolerate_missing: ``True`` 时允许裁掉旧代际里缺文件的记录后继续，
            语义同 :func:`_collect_unlocked`。
        document: 已解析的下载清单；同一任务里刷新过清单时直接传入，避免重复读盘解析。

    Returns:
        GenerationIndex: 已发布并激活的索引。

    Raises:
        CollectionInProgressError: 同一游戏已有采集任务。
        与 :func:`_collect_unlocked` 相同的采集错误。
    """
    with game_collection_lock(library_root, game_id):
        return _collect_unlocked(
            library_root,
            game_id,
            scope,
            cdn,
            cache_dir,
            index_path,
            opener=opener,
            allow_version_change=allow_version_change,
            report_path=report_path,
            on_progress=on_progress,
            should_cancel=should_cancel,
            prune_keep=prune_keep,
            download_workers=download_workers,
            module=module,
            force_export=force_export,
            partial_downloads=partial_downloads,
            overlay=overlay,
            tolerate_missing=tolerate_missing,
            document=document,
        )
