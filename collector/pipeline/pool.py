"""不拖住进程退出的守护线程池(下载与导出并发用)。

不能用 ``concurrent.futures.ThreadPoolExecutor``:它的工作线程会在解释器退出时
被 atexit 钩子逐个 ``join``。下载线程卡在 socket 读上时(单包 300 秒超时,失败
还会重试),用户退出或重启程序后进程无法结束,仍持有游戏采集文件锁;新实例
启动后所有任务都会报「已有任务在跑」。这里的线程全部是守护线程,也不登记退出
等待:取消或退出时不等在途请求,由操作系统在进程结束时回收。

取消或失败后,在途下载线程仍可能稍后把同一个包写进缓存,所以缓存写入必须
原子替换(见 ``collector.fetch``),新任务才不会读到写了一半的文件。
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from collector.pipeline.errors import Cancelled


class DaemonPool:
    """有并发上限的守护线程池,接口只保留流水线用到的 ``submit``/``shutdown``。"""

    def __init__(self, max_workers: int, *, thread_name_prefix: str = "dsv-pool") -> None:
        """构造线程池;工作线程按需创建,不超过 ``max_workers`` 个。

        Args:
            max_workers: 并发上限(小于 1 按 1 处理)。
            thread_name_prefix: 工作线程名前缀。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self._max_workers = max(1, int(max_workers))
        self._prefix = thread_name_prefix
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._lock = threading.Lock()
        # 空闲工作线程计数:提交任务时能拿到空闲令牌就不必新建线程。
        self._idle = threading.Semaphore(0)
        self._threads: list[threading.Thread] = []
        self._closed = False

    def submit(
        self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any
    ) -> Future:
        """把一次调用交给工作线程执行,返回标准 Future。

        Args:
            fn: 无参数包装前的可调用对象。
            *args: 传给 ``fn`` 的位置参数。
            **kwargs: 传给 ``fn`` 的关键字参数。

        Returns:
            Future: 完成时带回 ``fn`` 的返回值或异常。

        Raises:
            RuntimeError: 线程池已经关闭。

        复杂度:
            时间/空间 O(1)。
        """
        future: Future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("线程池已关闭")
            self._queue.put((future, fn, args, kwargs))
            if not self._idle.acquire(blocking=False) and len(self._threads) < self._max_workers:
                thread = threading.Thread(
                    target=self._worker,
                    name=f"{self._prefix}-{len(self._threads)}",
                    daemon=True,
                )
                self._threads.append(thread)
                thread.start()
        return future

    def _worker(self) -> None:
        """循环取任务执行;收到 ``None`` 哨兵或队列清空后退出。

        Returns:
            None

        复杂度:
            每次任务 O(调用耗时)。
        """
        while True:
            item = self._queue.get()
            if item is None:
                return
            future, fn, args, kwargs = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:  # 异常交给 Future,不能让 worker 退出
                future.set_exception(exc)
            else:
                future.set_result(result)
            finally:
                self._idle.release()

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """关闭线程池;取消时传 ``wait=False`` 立即返回,不等在途请求。

        Args:
            wait: 为真时等待已创建的线程退出(在途任务卡住时可能很久)。
            cancel_futures: 为真时取消仍在队列里、尚未开始执行的任务。

        Returns:
            None

        复杂度:
            ``wait=False`` 时 O(队列长度);``wait=True`` 时再加等待线程的时间。
        """
        with self._lock:
            if not self._closed:
                self._closed = True
                if cancel_futures:
                    while True:
                        try:
                            item = self._queue.get_nowait()
                        except queue.Empty:
                            break
                        if item is not None:
                            item[0].cancel()
                threads = list(self._threads)
                for _ in threads:
                    self._queue.put(None)
            else:
                threads = list(self._threads)
        if wait:
            for thread in threads:
                if thread is not threading.current_thread():
                    thread.join()


def wait_for_result(future: Future, should_cancel=None, *, poll_seconds: float = 0.2) -> Any:
    """等待 Future 结果,期间定期检查取消;命中即抛 Cancelled,不等在途任务。

    Args:
        future: 要等待的 Future。
        should_cancel: 可选的无参取消谓词。
        poll_seconds: 轮询间隔(秒)。

    Returns:
        任意: Future 的返回值。

    Raises:
        Cancelled: 等待期间 ``should_cancel()`` 返回真。
        其它: Future 内调用抛出的异常原样向上抛。

    复杂度:
        时间 O(实际等待时长),空间 O(1)。
    """
    while not future.done():
        if should_cancel is not None and should_cancel():
            raise Cancelled("采集已取消")
        try:
            return future.result(timeout=poll_seconds)
        except TimeoutError:
            continue
    return future.result()
