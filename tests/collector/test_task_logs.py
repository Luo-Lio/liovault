"""任务时间线的格式、有界保留与生命周期记录。"""

import re
import threading
import time

from collector.pipeline import Cancelled, ProgressEvent
from collector.task_logs import TaskLogStore
from collector.tasks import TaskManager, TaskState
from tests.helpers import wait_until


def test_store_formats_local_time_and_tracks_thread_local_task():
    """begin/end 绑定当前任务，append 使用本地时分秒格式。"""
    store = TaskLogStore()
    assert store.current() is None

    store.begin("task-a")
    assert store.current() == "task-a"
    assert store.has("task-a")
    store.append("task-a", "任务开始 · tskx")

    assert re.fullmatch(r"\d\d:\d\d:\d\d 任务开始 · tskx", store.lines("task-a")[0])
    store.end()
    assert store.current() is None


def test_store_retains_exactly_300_latest_lines():
    """单任务时间线在 299、300、301 行边界上按 deque 上限淘汰旧行。"""
    store = TaskLogStore()
    for index in range(299):
        store.append("task", str(index))
    assert len(store.lines("task")) == 299

    store.append("task", "299")
    assert len(store.lines("task")) == 300
    store.append("task", "300")
    lines = store.lines("task")
    assert len(lines) == 300
    assert lines[0].endswith(" 1")
    assert lines[-1].endswith(" 300")


def test_store_retains_at_most_50_tasks():
    """第 51 个任务进入后，最早任务被淘汰，后续任务仍可查询。"""
    store = TaskLogStore()
    for index in range(49):
        store.begin(str(index))
        store.end()
    assert store.has("0")

    store.begin("49")
    store.end()
    assert store.has("0")
    assert store.has("49")

    store.begin("50")
    store.end()
    assert not store.has("0")
    assert store.has("1")
    assert store.has("50")
    assert store.lines("missing") == []


def test_task_manager_logs_start_progress_and_success_terminal():
    """成功任务按序写入开始、进度和完成行，未知任务返回空列表。"""
    store = TaskLogStore()

    def runner(payload, on_progress, should_cancel):
        on_progress(ProgressEvent("download", 2, 3, "bundle-a"))
        on_progress(ProgressEvent("export", 1, 1, ""))
        return "g0001"

    manager = TaskManager(runner, log_store=store)
    task_id = manager.start({"game": "tskx"})
    wait_until(lambda: manager.get(task_id).state is TaskState.DONE)

    lines = manager.task_log(task_id)
    assert len(lines) == 4
    assert lines[0].endswith(" 任务开始 · tskx")
    assert lines[1].endswith(" [download] 2/3 bundle-a")
    assert lines[2].endswith(" [export] 1/1")
    assert lines[3].endswith(" 任务完成")
    assert manager.task_log("unknown") == []


def test_task_manager_logs_cancel_terminal():
    """runner 响应协作取消后，时间线记录取消终态。"""
    entered = threading.Event()
    store = TaskLogStore()

    def runner(payload, on_progress, should_cancel):
        entered.set()
        while not should_cancel():
            time.sleep(0.01)
        raise Cancelled()

    manager = TaskManager(runner, log_store=store)
    task_id = manager.start({"game": "tskx"})
    assert entered.wait(5)
    assert manager.cancel(task_id)
    wait_until(lambda: manager.get(task_id).state is TaskState.CANCELLED)

    assert manager.task_log(task_id)[-1].endswith(" 任务取消")


def test_task_manager_logs_failure_reason():
    """失败终态写入用户可读错误原因。"""
    store = TaskLogStore()
    manager = TaskManager(
        lambda payload, on_progress, should_cancel: (_ for _ in ()).throw(RuntimeError("boom")),
        log_store=store,
    )
    task_id = manager.start({"game": "tskx"})
    wait_until(lambda: manager.get(task_id).state is TaskState.FAILED)

    assert manager.task_log(task_id)[-1].endswith(" 任务失败: RuntimeError: boom")
