"""导出已选 bundle，并按顺序写入当前代际。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from collector.fetch import no_proxy_opener
from collector.pipeline import download as _download
from collector.pipeline.pool import DaemonPool, wait_for_result
from collector.pipeline.progress import _notify, _raise_if_cancelled
from collector.unity import ExportResult, export_entries
from core.library.schema import LibraryFile, SourceRef
from core.library.writer import GenerationWriter
from core.module import optional_capability


def _export_batch(module: Any, raw: bytes, entries: list[dict[str, Any]]) -> ExportResult:
    """导出单个包；游戏模块可声明 ``export_bundle`` 覆盖通用导出器。

    预制体、图集裁切这类按游戏资源形态合成的素材无法由通用
    :func:`collector.unity.export_entries` 处理。模块提供 ``export_bundle(raw, entries)``
    时由它决定导出方式，未提供时保持原行为。

    Args:
        module: 已解析的游戏模块。
        raw: bundle 原始字节。
        entries: 该包的条目列表，每项至少含 ``key`` 与 ``role``。

    Returns:
        ExportResult: 与通用导出器相同结构的结果。
    """
    custom = optional_capability(module, "export_bundle")
    if callable(custom):
        return custom(raw, entries)
    return export_entries(raw, entries)


class StreamingExporter:
    """边下载边导出：下载线程取包，导出线程池解码，主线程按收到顺序落盘。

    下载阶段把包字节交给 :meth:`consume`，导出任务立刻进入线程池；同时在途
    的导出最多为并发数的两倍，主线程每收一个包就把最早的导出结果写入暂存。
    网络、解码与写盘因此重叠，条目仍按包只解析一次，不再等全部下载结束再
    重读缓存。
    """

    def __init__(
        self,
        selected: list[dict[str, Any]],
        module: Any,
        writer: GenerationWriter,
        on_progress=None,
        should_cancel=None,
        export_workers: int = 1,
    ) -> None:
        """按主 bundle 分组条目并保存写入器。"""
        self.module = module
        self.writer = writer
        self.on_progress = on_progress
        self.should_cancel = should_cancel
        self.result = ExportResult()
        self.prewritten_files: dict[tuple[str, str], list[LibraryFile]] = {}
        self.total = len(selected)
        self.exported_entries = 0
        self._source_by_key_role = {
            (str(entry["key"]), str(entry["role"])): entry for entry in selected
        }
        self._source_by_key: dict[str, dict[str, Any]] = {}
        for entry in selected:
            self._source_by_key.setdefault(str(entry["key"]), entry)
        self._by_bundle: dict[str, list[dict[str, Any]]] = {}
        for entry in selected:
            refs = entry.get("bundle_refs", [])
            primary = str(refs[0].get("name", "")) if refs else ""
            self._by_bundle.setdefault(primary, []).append(
                {"key": entry["key"], "role": entry["role"], "bundle_refs": refs}
            )
        self._workers = min(8, max(1, int(export_workers)))
        self._pending: list[tuple[str, int, Any]] = []
        self._pool = DaemonPool(
            self._workers, thread_name_prefix="dsv-stream-export"
        )

    def consume(self, name: str, raw: bytes) -> None:
        """把一个刚下载完的包交给导出线程池；没有对应条目时直接忽略。"""
        entries = self._by_bundle.pop(name, None)
        if not entries:
            return
        _raise_if_cancelled(self.should_cancel)
        future = self._pool.submit(_export_batch, self.module, raw, entries)
        self._pending.append((name, len(entries), future))
        # 导出落后于下载时先提交最早的结果，把在途包限制在两倍并发数内。
        if len(self._pending) >= self._workers * 2:
            self._commit_one()

    def _commit_one(self) -> None:
        """等最早提交的导出完成，把文件串行写入暂存。"""
        _raise_if_cancelled(self.should_cancel)
        _name, count, future = self._pending.pop(0)
        # 导出是 CPU 解码，一般很快；轮询等待让取消在解码卡住时也能生效。
        exported = wait_for_result(future, self.should_cancel)
        for key, role, original_name, data in exported.files:
            source_entry = (
                self._source_by_key_role.get((key, role))
                or self._source_by_key.get(key)
            )
            if source_entry is None:
                continue
            file = self.writer.add_file(
                str(source_entry["kind"]), role, original_name, data
            )
            self.prewritten_files.setdefault((key, role), []).append(file)
        self.result.failures.extend(exported.failures)
        self.result.missing.extend(exported.missing)
        self.result.not_exportable.extend(exported.not_exportable)
        self.exported_entries += count

    def close(self) -> None:
        """取消尚未开始的导出并关闭线程池；已在解码的任务自行收尾。"""
        for _name, _count, future in self._pending:
            future.cancel()
        self._pending.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def finish(self) -> tuple[ExportResult, dict[tuple[str, str], list[LibraryFile]]]:
        """提交全部剩余导出并返回累计结果；取消时停止并关闭线程池。"""
        try:
            while self._pending:
                self._commit_one()
        except BaseException:
            self.close()
            raise
        self._pool.shutdown(wait=True)
        return self.result, self.prewritten_files


def _export_selected_streaming(
    selected: list[dict[str, Any]],
    bundles: dict[str, dict[str, Any]],
    module: Any,
    writer: GenerationWriter,
    cdn: str,
    cache_dir: str | Path,
    opener: Any,
    source: SourceRef,
    on_progress=None,
    should_cancel=None,
    export_workers: int = 1,
) -> tuple[ExportResult, dict[tuple[str, str], list[LibraryFile]]]:
    """并行逐包读取、导出，并由调用线程有界串行写出素材。

    Args:
        selected: 待导出的下载条目(已剔除可复用条目)。
        bundles: bundle 名到引用的映射，供每包校验读取。
        module: 声明 ``stream_bundles`` 的游戏模块。
        writer: 当前 generation 的事务写入器。
        cdn: 通用 collector 的 CDN 根地址。
        cache_dir: bundle 缓存根目录。
        opener: 通用 downloader 的 opener。
        source: 本 generation 的源身份。
        on_progress: 每个 bundle 导出后接收一次进度。
        should_cancel: 每个 bundle 导出前的协作式取消谓词。
        export_workers: 读取与导出并发数；同时在途的 bundle 最多为其两倍。

    Returns:
        tuple: 导出失败/不可导出信息，以及已写入暂存区的 ``(key, role)`` 文件映射。

    Raises:
        Cancelled: 某个导出批次开始前收到取消请求。
        RuntimeError: bundle loader 返回空或非 bytes 内容。

    复杂度:
        时间约为 O(选中 bundle 字节总量 / 并发数 + 输出字节数 + 条目数)，空间
        O(在途 bundle 数 × 单包输入与输出 + 文件元数据)。
    """
    by_bundle: dict[str, list[dict[str, Any]]] = {}
    result = ExportResult()
    prewritten_files: dict[tuple[str, str], list[LibraryFile]] = {}
    source_by_key_role = {
        (str(entry["key"]), str(entry["role"])): entry for entry in selected
    }
    # 模块可以为同一资源键产出计划外的附加文件（如立绘的分层图）。这类文件沿用
    # 该键的 kind 落盘，由索引组装并入同一条目，不单独成条目。
    source_by_key: dict[str, dict[str, Any]] = {}
    for entry in selected:
        source_by_key.setdefault(str(entry["key"]), entry)
    for entry in selected:
        refs = entry.get("bundle_refs", [])
        primary = str(refs[0].get("name", "")) if refs else ""
        by_bundle.setdefault(primary, []).append(
            {"key": entry["key"], "role": entry["role"], "bundle_refs": refs}
        )
    total = len(selected)
    exported_entries = 0
    items = list(by_bundle.items())
    workers = min(8, max(1, int(export_workers)))
    window = workers * 2

    def thread_opener():
        current = getattr(_download._DOWNLOAD_LOCAL, "opener", None)
        if current is None:
            current = opener if opener is not None else no_proxy_opener()
            _download._DOWNLOAD_LOCAL.opener = current
        return current

    def export_one(name: str, entries: list[dict[str, Any]]) -> ExportResult:
        ref = bundles.get(name)
        raw = (
            _download._fetch_bundle_bytes(
                module, cdn, name, ref, cache_dir, thread_opener(), source
            )
            if ref is not None
            else b""
        )
        try:
            return _export_batch(module, raw, entries)
        finally:
            del raw

    pool = DaemonPool(workers, thread_name_prefix="dsv-export")
    pending: dict[int, Any] = {}
    next_submit = 0
    try:
        while next_submit < min(window, len(items)):
            _raise_if_cancelled(should_cancel)
            name, entries = items[next_submit]
            pending[next_submit] = pool.submit(export_one, name, entries)
            next_submit += 1

        next_commit = 0
        while next_commit < len(items):
            _raise_if_cancelled(should_cancel)
            exported = wait_for_result(pending.pop(next_commit), should_cancel)
            name, entries = items[next_commit]
            for key, role, original_name, data in exported.files:
                source_entry = source_by_key_role.get((key, role)) or source_by_key.get(key)
                if source_entry is None:
                    continue
                file = writer.add_file(str(source_entry["kind"]), role, original_name, data)
                prewritten_files.setdefault((key, role), []).append(file)
            result.failures.extend(exported.failures)
            result.missing.extend(exported.missing)
            result.not_exportable.extend(exported.not_exportable)
            exported_entries += len(entries)
            _notify(
                on_progress, "export", exported_entries, total,
                f"已导出 {exported_entries}/{total} 条",
            )
            del exported
            next_commit += 1
            if next_submit < len(items):
                _raise_if_cancelled(should_cancel)
                name, entries = items[next_submit]
                pending[next_submit] = pool.submit(export_one, name, entries)
                next_submit += 1
    except BaseException:
        for future in pending.values():
            future.cancel()
        # 取消或失败时不等在途读取/解码；守护线程收尾即可，不能拖住退出。
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return result, prewritten_files


def _export_selected(
    selected: list[dict[str, Any]],
    raw_bundles: dict[str, bytes],
    on_progress=None,
    should_cancel=None,
    module: Any | None = None,
) -> ExportResult:
    """按主 bundle 分组导出选中的资源条目。

    一个 bundle 只解析一次（``export_entries`` 的解析是导出阶段真正的工作单位），
    因此取消检查点与进度上报都**按批次**发生；批内条目一次性导出完成，按条目
    逐条上报只是把同一时刻的完成量拆开发送，故不这么做。

    Args:
        selected: 范围命中的下载清单条目。
        raw_bundles: 已下载的 bundle 字节，按包名索引。
        on_progress: 进度回调；每个批次完成后上报累计已导出条目数。
        should_cancel: 取消谓词；每个批次开始前检查，命中抛 :class:`Cancelled`。
        module: 可选游戏模块；提供 ``export_bundle`` 时按游戏规则导出。

    Returns:
        ExportResult: 合并后的导出文件、失败与不可导出键列表。

    Raises:
        Cancelled: 批次开始前 ``should_cancel()`` 为真。

    复杂度:
        时间 O(包字节解析总量 + 条目数)，空间 O(包字节总量)。
    """
    by_bundle: dict[str, list[dict[str, Any]]] = {}
    result = ExportResult()
    for entry in selected:
        refs = entry.get("bundle_refs", [])
        primary = str(refs[0].get("name", "")) if refs else ""
        # 模块可能要为一条资源读取整个依赖闭包（如窗口场景要图集与字体包），
        # 因此把闭包一并带上；通用导出器只读 key/role，多余字段无副作用。
        by_bundle.setdefault(primary, []).append(
            {"key": entry["key"], "role": entry["role"], "bundle_refs": refs}
        )
    total = len(selected)
    exported_entries = 0
    for bundle, entries in by_bundle.items():
        _raise_if_cancelled(should_cancel)
        exported = _export_batch(module, raw_bundles.get(bundle, b""), entries)
        result.files.extend(exported.files)
        result.failures.extend(exported.failures)
        result.missing.extend(exported.missing)
        result.not_exportable.extend(exported.not_exportable)
        exported_entries += len(entries)
        _notify(
            on_progress, "export", exported_entries, total,
            f"已导出 {exported_entries}/{total} 条",
        )
    return result
