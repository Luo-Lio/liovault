"""守护线程池回归:取消不等待、任务卡住不拖住进程退出。"""

import pathlib
import subprocess
import sys
import threading
import time

from collector.pipeline.errors import Cancelled
from collector.pipeline.pool import DaemonPool, wait_for_result


def test_cancel_runner_returns_while_task_is_stuck():
    """wait_for_result 每轮检查取消,在途任务卡住时也能立即抛 Cancelled。"""
    release = threading.Event()
    started = threading.Event()
    pool = DaemonPool(1, thread_name_prefix="dsv-test-cancel")
    try:
        future = pool.submit(lambda: (started.set(), release.wait(30))[1])
        assert started.wait(5)
        cancelled = threading.Event()
        cancelled.set()
        began = time.monotonic()
        try:
            wait_for_result(future, cancelled.is_set)
        except Cancelled:
            pass
        else:
            raise AssertionError("取消没有生效")
        assert time.monotonic() - began < 1.0
        assert future.done() is False, "在途任务不应被假装取消"
    finally:
        release.set()
        pool.shutdown(wait=False, cancel_futures=True)


def test_shutdown_without_wait_returns_and_cancels_queued_futures():
    """取消路径的 shutdown(wait=False) 立即返回并取消还在排队的任务。"""
    release = threading.Event()
    started = threading.Event()
    pool = DaemonPool(1, thread_name_prefix="dsv-test-shutdown")
    try:
        running = pool.submit(lambda: (started.set(), release.wait(30))[1])
        queued = pool.submit(lambda: "should-not-run")
        assert started.wait(5)
        began = time.monotonic()
        pool.shutdown(wait=False, cancel_futures=True)
        assert time.monotonic() - began < 0.5
        assert queued.cancelled() is True
        assert running.done() is False
    finally:
        release.set()


def test_process_exits_while_pool_task_is_stuck(tmp_path):
    """线程池里有卡住的下载任务时,解释器退出不能被 atexit 等待拖住。"""
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    script = (
        "import threading, time\n"
        "from collector.pipeline.pool import DaemonPool\n"
        "pool = DaemonPool(2, thread_name_prefix='dsv-test-exit')\n"
        "started = threading.Event()\n"
        "pool.submit(lambda: (started.set(), threading.Event().wait(30))[1])\n"
        "started.wait(5)\n"
        "print('done', flush=True)\n"
    )
    began = time.monotonic()
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "done" in result.stdout
    assert time.monotonic() - began < 8.0
