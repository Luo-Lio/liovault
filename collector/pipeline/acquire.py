"""采集获取阶段：旧条目复用、bundle 下载与选中条目导出。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from collector.download_index import bundle_ref_map, write_back_bundle_refs
from collector.pipeline.download import _download_bundles
from collector.pipeline.errors import ExportIncomplete
from collector.pipeline.export import StreamingExporter, _export_selected
from collector.pipeline.progress import _notify, _raise_if_cancelled
from collector.pipeline.reuse import _reusable_entries
from collector.unity import ExportResult
from core.library.schema import GenerationIndex, LibraryFile
from core.library.writer import GenerationWriter
from core.module import optional_capability


@dataclass
class Acquisition:
    """下载与导出阶段的结果，供合并或增量观看分支使用。"""

    selected: list[dict[str, Any]]
    to_export: list[dict[str, Any]]
    exports: ExportResult
    prewritten_files: dict[tuple[str, str], list[LibraryFile]]
    reused_files: dict[str, list[LibraryFile]]
    download_failures: dict[str, str]


def acquire_entries(
    *,
    index_file: Path,
    doc: dict[str, Any],
    selected: list[dict[str, Any]],
    old: GenerationIndex | None,
    full_rebuild: bool,
    force_export: bool,
    partial_downloads: bool,
    module: Any,
    cdn: str,
    cache_dir: str | Path,
    opener: Any,
    source: Any,
    writer: GenerationWriter,
    download_workers: int,
    on_progress: Any,
    should_cancel: Any,
) -> Acquisition:
    """复用未变化条目，下载缺失 bundle 并导出选中条目。

    Returns:
        Acquisition: 过滤后的选中与待导出条目、导出结果与下载失败包。

    Raises:
        ExportIncomplete: 导出失败。
        Cancelled: 导出批次前的取消检查命中。
    """
    # 增量采集:包与角色都没变的条目直接沿用旧索引,不下载、不解包、不重写。
    # full_rebuild 下整代重建,禁用复用。
    reusable = (
        _reusable_entries(writer.game_root, old, selected)
        if old is not None and not full_rebuild and not force_export
        else {}
    )
    reused_files = {key: entry.files for key, entry in reusable.items()}
    to_export = [item for item in selected if str(item.get("key", "")) not in reusable]
    _notify(
        on_progress, "select", 1, 1,
        f"选中 {len(selected)} 条,复用 {len(reusable)} 条,待导出 {len(to_export)} 条",
    )
    stream_bundles = optional_capability(module, "stream_bundles") is True
    bundles = bundle_ref_map(to_export)
    allow_partial = bool(partial_downloads and old is not None and not full_rebuild)
    # 流式模块边下边导出：下载线程继续取包，主线程解包写文件，网络与解码
    # 重叠，不必等全部包下完再从头读一遍缓存。
    stream_exporter = (
        StreamingExporter(
            to_export, module, writer,
            # 导出与下载并行时先不推进度：导出百分比属于后段，提前上报会把
            # 下载进度顶到 65% 后长时间不动。下完全部包再一次性报导出结果。
            on_progress=None, should_cancel=should_cancel,
            export_workers=download_workers,
        )
        if stream_bundles
        else None
    )
    try:
        raw_bundles, measured, download_failures = _download_bundles(
            bundles,
            module,
            cdn,
            cache_dir,
            opener,
            source,
            stream_bundles=stream_bundles,
            download_workers=download_workers,
            on_progress=on_progress,
            should_cancel=should_cancel,
            tolerate_failures=allow_partial,
            on_bundle=stream_exporter.consume if stream_exporter is not None else None,
        )
    except BaseException:
        if stream_exporter is not None:
            stream_exporter.close()
        raise
    failed_bundles = set(download_failures)
    skipped_entries = 0
    if failed_bundles:
        def blocked(item: Mapping[str, Any]) -> bool:
            """条目是否引用了任一取包失败的 bundle。"""
            return any(
                isinstance(ref, Mapping)
                and str(ref.get("name", "")) in failed_bundles
                for ref in item.get("bundle_refs") or []
            )

        skipped = [item for item in to_export if blocked(item)]
        skipped_entries = len(skipped)
        if skipped:
            # 失败条目整条跳过，交给下面的旧代际合并保留原数据；已经取到的
            # 其它条目继续导出与发布，不再让一个坏包作废整批下载。
            failed_keys = {str(item.get("key", "")) for item in skipped}
            selected = [
                item for item in selected if str(item.get("key", "")) not in failed_keys
            ]
            to_export = [item for item in to_export if not blocked(item)]
            bundles = bundle_ref_map(to_export)
        _notify(
            on_progress, "download", 1, 1,
            f"{len(failed_bundles)} 个包下载失败，跳过 {skipped_entries} 条；"
            "其余条目继续发布",
        )
    if measured:
        write_back_bundle_refs(doc, measured, index_file)
    # 取消检查点②在导出批次内部：每个导出批次开始前。
    if stream_bundles and stream_exporter is not None:
        exports, prewritten_files = stream_exporter.finish()
        if stream_exporter.total:
            _notify(
                on_progress, "export",
                stream_exporter.exported_entries, stream_exporter.total,
                f"边下边导出完成:{stream_exporter.exported_entries}/{stream_exporter.total} 条",
            )
    else:
        exports = _export_selected(
            to_export, raw_bundles, on_progress=on_progress,
            should_cancel=should_cancel, module=module,
        )
        prewritten_files = {}
    if exports.failures:
        raise ExportIncomplete("导出失败:" + "; ".join(exports.failures))
    # 取消检查点③：合并前（合并会往暂存里复制旧代际的全部文件，不该白做）。
    _raise_if_cancelled(should_cancel)
    return Acquisition(
        selected=selected,
        to_export=to_export,
        exports=exports,
        prewritten_files=prewritten_files,
        reused_files=reused_files,
        download_failures=download_failures,
    )
