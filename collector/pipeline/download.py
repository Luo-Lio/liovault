"""下载 bundle 字节并汇总下载进度与结果。"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping
from concurrent.futures import FIRST_COMPLETED, wait
from pathlib import Path
from typing import Any

from collector.fetch import fetch_bundle, no_proxy_opener
from collector.pipeline.errors import Cancelled
from collector.pipeline.pool import DaemonPool, wait_for_result
from collector.pipeline.progress import _notify, _raise_if_cancelled
from core.library.schema import SourceRef
from core.module import optional_capability

_DOWNLOAD_LOCAL = threading.local()


def _fetch_bundle_bytes(
    module: Any | None,
    cdn: str,
    name: str,
    ref: Mapping[str, Any],
    cache_dir: str | Path,
    opener: Any,
    source: SourceRef,
) -> bytes:
    """按游戏模块能力读取单个 bundle，并拒绝空或非字节结果。

    Args:
        module: 已解析游戏模块；可实现本地或远端 ``fetch_bundle``。
        cdn: 通用 collector 的 CDN 根地址。
        name: bundle 名称。
        ref: 下载清单中的 bundle 引用。
        cache_dir: bundle 缓存根目录。
        opener: 通用 downloader 的 opener。
        source: 本 generation 的源身份。

    Returns:
        bytes: 完整 bundle 字节。

    Raises:
        RuntimeError: 加载器返回空或非 bytes 内容。
        OSError: 读取本地缓存失败。

    复杂度:
        时间 O(bundle 字节数)，空间 O(bundle 字节数)。
    """
    # 跨版本继承的摘要只用于增量复用判断，不是本次官方清单的承诺：
    # 官方同名重发内容时必须接受实测新哈希，而不是让任务失败。
    effective = dict(ref)
    if effective.pop("sha256Inherited", False):
        effective.pop("sha256", None)
    module_fetch = optional_capability(module, "fetch_bundle")
    if callable(module_fetch):
        raw = module_fetch(effective, cache_dir=Path(cache_dir), source=source, opener=opener)
    else:
        digest = effective.get("sha256")
        raw = fetch_bundle(
            cdn,
            name,
            cache_dir,
            opener=opener,
            expected_sha256=digest if isinstance(digest, str) and digest else None,
            catalog_version=source.asset_version,
        )
    if not isinstance(raw, bytes) or not raw:
        raise RuntimeError(f"bundle loader 返回空或非 bytes 内容: {name!r}")
    return raw


def _download_bundles(
    bundles: Mapping[str, Mapping[str, Any]],
    module: Any | None,
    cdn: str,
    cache_dir: str | Path,
    opener,
    source: SourceRef,
    *,
    stream_bundles: bool,
    download_workers: int,
    on_progress=None,
    should_cancel=None,
    tolerate_failures: bool = False,
    on_bundle=None,
) -> tuple[dict[str, bytes], dict[str, tuple[int, str]], dict[str, str]]:
    """取全部待下载包；同名包只取一次，并发数受 ``download_workers`` 限制。

    Args:
        bundles: 包名到引用的映射（调用方已按包名去重）。
        module: 游戏模块，``fetch_bundle`` 由它实现。
        cdn: CDN 根地址。
        cache_dir: 下载缓存目录。
        opener: 可注入 opener；``None`` 时每个工作线程各建一个直连 opener。
        source: 本次代际的源身份。
        stream_bundles: 模块是否流式导出；为真时不保留原始字节。
        download_workers: 并发数，``<=1`` 走串行路径。
        on_progress: 进度回调；在**主线程**按完成顺序上报。
        should_cancel: 取消谓词；提交每个任务前与每次进度后检查一次，等待完成时
            每 0.2 秒检查一次，命中后不再等卡住的在途请求。
        tolerate_failures: 为真时单个包失败只记入错误表并继续取其余包；
            为假时保持原语义，任一包失败立即中止整批。
        on_bundle: 可选回调 ``on_bundle(name, raw)``，每个包取到并上报进度后
            立即调用；流式导出用它边下边导出，不再等全部包结束。回调在调用
            线程执行，内存窗口因此限制在 ``2 × download_workers`` 个包。

    Returns:
        tuple: ``(未流式时的包字节, 包名 -> (字节数, SHA-256), 包名 -> 错误)``。

    Raises:
        Cancelled: 任一检查点命中。
        RuntimeError: ``tolerate_failures=False`` 时任一个包取源失败；在途请求
            收尾后抛出，已下的包留在缓存里。

    复杂度:
        时间 O(下载字节总量 / 并发数)，空间 O(未流式时的包总量 + 并发数个在途包)。
    """
    items = list(bundles.items())
    total = len(items)
    raw_bundles: dict[str, bytes] = {}
    measured: dict[str, tuple[int, str]] = {}
    failures: dict[str, str] = {}
    workers = max(1, int(download_workers))
    # 清单给了每个包的大小就直接用；有任何一项缺失或为 0 就当作总量未知，
    # 只报已完成字节，不猜分母。
    total_bytes = 0
    for _name, ref in items:
        try:
            size = int(ref.get("bytes") or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0:
            total_bytes = 0
            break
        total_bytes += size
    bytes_total = total_bytes if total_bytes > 0 else None
    bytes_done = 0

    def absorb(name: str, raw: bytes, position: int) -> None:
        nonlocal bytes_done
        measured[name] = (len(raw), hashlib.sha256(raw).hexdigest())
        bytes_done += len(raw)
        if not stream_bundles:
            raw_bundles[name] = raw
        _notify(
            on_progress, "download", position, total, name,
            bytes_done=bytes_done, bytes_total=bytes_total,
        )

    if workers == 1 or total <= 1:
        # 串行也放到守护线程里跑：网络请求卡住时主线程仍能按 0.2 秒轮询取消，
        # 命中后立刻退出，不把任务锁和进程退出一起拖住。
        pool = DaemonPool(1, thread_name_prefix="dsv-download")
        try:
            for position, (name, ref) in enumerate(items, start=1):
                # 取消检查点①：每个下载项开始前。
                _raise_if_cancelled(should_cancel)
                future = pool.submit(
                    _fetch_bundle_bytes, module, cdn, name, ref, cache_dir, opener, source
                )
                try:
                    raw = wait_for_result(future, should_cancel)
                except Cancelled:
                    raise
                except Exception as exc:
                    if not tolerate_failures:
                        raise
                    failures[name] = f"{type(exc).__name__}: {exc}"
                    continue
                absorb(name, raw, position)
                if on_bundle is not None:
                    on_bundle(name, raw)
        except BaseException:
            # 取消或失败时不等在途请求；它在线程结束后自行收尾。
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        return raw_bundles, measured, failures

    def thread_opener():
        """每线程一个 opener：urllib 的 OpenerDirector 不适合跨线程共用。"""
        current = getattr(_DOWNLOAD_LOCAL, "opener", None)
        if current is None:
            current = opener if opener is not None else no_proxy_opener()
            _DOWNLOAD_LOCAL.opener = current
        return current

    def one(name: str, ref: Mapping[str, Any]) -> bytes:
        return _fetch_bundle_bytes(module, cdn, name, ref, cache_dir, thread_opener(), source)

    pool = DaemonPool(workers, thread_name_prefix="dsv-download")
    if on_bundle is not None:
        window = workers * 2
        # 边下边导出：在途窗口限制在 2×workers，回调消费完一个再补下一个，
        # 既不会把所有包堆在内存里，也不用等全部下载结束才开始导出。
        pending: dict[Any, str] = {}
        iterator = iter(items)

        def submit_next() -> bool:
            """补一个下载任务；没有剩余项时返回 ``False``。"""
            try:
                name, ref = next(iterator)
            except StopIteration:
                return False
            _raise_if_cancelled(should_cancel)
            pending[pool.submit(one, name, ref)] = name
            return True

        try:
            for _ in range(min(window, total)):
                submit_next()
            position = 0
            while pending:
                _raise_if_cancelled(should_cancel)
                # 带超时地等：全部在途请求都卡住时，取消也要在 0.2 秒内生效。
                done, _ = wait(
                    tuple(pending), timeout=0.2, return_when=FIRST_COMPLETED
                )
                for future in done:
                    name = pending.pop(future)
                    position += 1
                    try:
                        raw = future.result()
                    except Exception as exc:
                        if not tolerate_failures:
                            raise
                        failures[name] = f"{type(exc).__name__}: {exc}"
                        submit_next()
                        continue
                    absorb(name, raw, position)
                    on_bundle(name, raw)
                    submit_next()
        except BaseException:
            for future in pending:
                future.cancel()
            # 取消或失败时不等在途请求，让任务立刻收尾并释放采集锁。
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)
        return raw_bundles, measured, failures

    futures = {}
    try:
        for name, ref in items:
            _raise_if_cancelled(should_cancel)
            futures[pool.submit(one, name, ref)] = name
        position = 0
        pending_set = set(futures)
        while pending_set:
            _raise_if_cancelled(should_cancel)
            done, pending_set = wait(
                pending_set, timeout=0.2, return_when=FIRST_COMPLETED
            )
            for future in done:
                name = futures[future]
                position += 1
                try:
                    raw = future.result()
                except Exception as exc:
                    if not tolerate_failures:
                        raise
                    failures[name] = f"{type(exc).__name__}: {exc}"
                    continue
                absorb(name, raw, position)
                # 取消检查点②：进度回调之后再看一次，取消后不再补下剩余包。
                _raise_if_cancelled(should_cancel)
    except BaseException:
        for future in futures:
            future.cancel()
        # 取消或失败时不等在途请求，让任务立刻收尾并释放采集锁。
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return raw_bundles, measured, failures
