"""任务化用例:五态 wire、失败记 error、未知 id 抛 KeyError、取消确定性收口。

用例覆盖取消与进度契约;取消用 ``threading.Event`` 屏障做成
**确定性**用例(不靠 sleep 猜时序),保证每个后台线程都有界结束。
"""

import dataclasses
import threading
import time

import pytest

from collector.pipeline import Cancelled, ProgressEvent
from collector.tasks import (
    DEFAULT_RETENTION_SECONDS,
    DuplicateTaskError,
    TaskBlocked,
    TaskManager,
    TaskRecord,
    TaskState,
)
from tests.helpers import wait_until


def test_cancel_is_deterministic_with_barrier_runner():
    """取消靠 ``should_cancel()`` 轮询:命中后 runner 自己收尾并抛 Cancelled。"""
    entered, released = threading.Event(), threading.Event()
    def runner(payload, on_progress, should_cancel):
        entered.set()
        while not should_cancel():
            time.sleep(0.01)
        released.set()
        raise Cancelled()
    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    assert entered.wait(5) and mgr.cancel(tid) is True and released.wait(5)
    wait_until(lambda: mgr.get(tid).state is TaskState.CANCELLED)
    assert mgr.get(tid).state is TaskState.CANCELLED


def test_all_five_states_serialize_to_lowercase_wire():
    for state, wire in [(TaskState.PENDING, "pending"), (TaskState.RUNNING, "running"),
                        (TaskState.DONE, "done"), (TaskState.FAILED, "failed"), (TaskState.CANCELLED, "cancelled")]:
        assert TaskRecord("i", "tskx", {}, state, None, None, None, "t", None).to_wire()["state"] == wire


def test_task_failure_records_error():
    mgr = TaskManager(lambda p, prog, cancel: (_ for _ in ()).throw(RuntimeError("boom")))
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.FAILED)
    assert "boom" in mgr.get(tid).error


def test_unknown_task_id_raises_keyerror():
    with pytest.raises(KeyError):
        TaskManager(lambda *a: "g0001").get("nope")


# --- 追加用例:wire 细节、成功路径、取消边界与线程有界结束 --------------------------


def test_wire_serializes_progress_event_and_scope():
    """``progress`` 必须转成 ``{phase,done,total,message}``,不是 dataclass 本体。"""
    event = ProgressEvent("download", 2, 3, "b.bundle")
    wire = TaskRecord("i", "tskx", {"groups": ["g"]}, TaskState.RUNNING, event,
                      None, None, "t", None).to_wire()
    assert wire["progress"] == {"phase": "download", "done": 2, "total": 3, "message": "b.bundle"}
    assert wire["scope"] == {"groups": ["g"]}
    assert wire["generation"] is None and wire["ended_at"] is None


def test_wire_progress_is_null_before_first_event():
    """首个事件之前 ``progress`` 是 ``null``(不得伪造 0/0 的假进度)。"""
    wire = TaskRecord("i", "tskx", {}, TaskState.PENDING, None, None, None, "t", None).to_wire()
    assert wire["progress"] is None


def test_success_records_generation_and_clears_error():
    """runner 的返回值即新代际 id;成功路径不得带 error。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0007")
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    record = mgr.get(tid)
    assert (record.generation, record.error) == ("g0007", None)
    assert record.to_wire()["generation"] is None
    assert record.ended_at is not None


def test_wire_hides_version_ids_and_internal_paths_from_progress_and_errors():
    """任务抽屉只接收脱敏后的错误与进度文案。"""
    wire = TaskRecord(
        "i", "tskx", {}, TaskState.FAILED,
        ProgressEvent("publish", 1, 1, "已发布 g0007"),
        "FileNotFoundError: generations/tskx/g0007/index.json", "g0007", "t", "t",
    ).to_wire()

    assert "g0007" not in wire["progress"]["message"]
    assert "g0007" not in wire["error"]
    assert "generations/" not in wire["error"]
    assert wire["generation"] is None


def test_progress_callback_updates_record():
    """``on_progress`` 收到的最后一个事件必须出现在快照里。"""
    def runner(payload, on_progress, should_cancel):
        on_progress(ProgressEvent("select", 1, 1, "选中 1 条"))
        return "g0001"
    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    assert mgr.get(tid).progress == ProgressEvent("select", 1, 1, "选中 1 条")


def test_record_scope_is_payload_without_game():
    """``scope`` = 请求 payload 去掉 ``game``(game 有独立字段,不重复)。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    tid = mgr.start({"game": "tskx", "groups": ["BGM_A001"], "limit": 1})
    record = mgr.get(tid)
    assert record.game == "tskx"
    assert record.scope == {"groups": ["BGM_A001"], "limit": 1}


def test_start_rejects_non_dict_payload():
    """fail-closed:payload 不是 dict 时显式报错,不静默当成空任务。"""
    with pytest.raises(TypeError):
        TaskManager(lambda *a: "g0001").start(["not", "a", "dict"])


def test_start_returns_before_runner_finishes():
    """``start`` 必须立即返回(任务在后台线程跑),否则向导的 POST 会挂住。"""
    release = threading.Event()
    def runner(payload, on_progress, should_cancel):
        release.wait(5)          # 屏障:释放前线程一直活着,但 start 已经返回
        return "g0001"
    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    assert mgr.get(tid).state in (TaskState.PENDING, TaskState.RUNNING)
    release.set()                # 释放屏障 -> 线程有界结束,不留悬挂线程
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    assert mgr.get(tid).generation == "g0001"


def test_cancel_unknown_task_raises_keyerror():
    """fail-closed:未知任务 id 不得静默返回 False。"""
    with pytest.raises(KeyError):
        TaskManager(lambda *a: "g0001").cancel("nope")


def test_cancel_finished_task_returns_false():
    """已结束的任务无可取消,cancel 返回 False 而不是谎报 True。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    assert mgr.cancel(tid) is False


def test_list_returns_snapshots_in_start_order():
    """``list`` 按启动顺序返回快照(UI 的任务列表就是这个顺序)。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    first, second = mgr.start({"game": "tskx"}), mgr.start({"game": "tskx"})
    wait_until(lambda: all(mgr.get(tid).state is TaskState.DONE for tid in (first, second)))
    assert [record.id for record in mgr.list()] == [first, second]
    assert all(isinstance(record, TaskRecord) for record in mgr.list())


def test_get_returns_snapshot_not_live_object():
    """``get`` 返回的是不可变快照:取到之后任务继续推进也不会改动它。"""
    release = threading.Event()
    def runner(payload, on_progress, should_cancel):
        release.wait(5)
        on_progress(ProgressEvent("select", 1, 1, "选中 1 条"))
        return "g0001"
    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    early = mgr.get(tid)
    release.set()
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    assert early.state in (TaskState.PENDING, TaskState.RUNNING)
    assert early.progress is None
    assert mgr.get(tid).progress == ProgressEvent("select", 1, 1, "选中 1 条")


# --- 资源去重、终态清理与总进度 ------------------------------------------------


def test_duplicate_active_scope_is_rejected():
    """同游戏、同范围的资源已有活动任务时不再新建。"""
    release = threading.Event()

    def runner(payload, on_progress, should_cancel):
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    first = mgr.start({"game": "tskx", "groups": ["a", "b"]})
    with pytest.raises(DuplicateTaskError) as caught:
        mgr.start({"game": "tskx", "groups": ["b", "a"]})
    assert caught.value.existing_id == first
    # 不同游戏或不同范围可以并行。
    other = mgr.start({"game": "tskx", "groups": ["c"]})
    assert other != first
    release.set()
    wait_until(lambda: all(
        mgr.get(tid).state is TaskState.DONE for tid in (first, other)
    ))


def test_scope_with_nested_dict_lists_starts_and_dedupes():
    """基础资料的 alternatives 是字典列表:不能因排序比较字典而启动失败。"""
    release = threading.Event()

    def runner(payload, on_progress, should_cancel):
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    first = mgr.start({
        "game": "dotabyss",
        "alternatives": [
            {"sections": ["story-script", "story-s"]},
            {"prefixes": ["Assets/A/", "Assets/B/"]},
        ],
    })
    with pytest.raises(DuplicateTaskError) as caught:
        mgr.start({
            "game": "dotabyss",
            "alternatives": [
                {"prefixes": ["Assets/B/", "Assets/A/"]},
                {"sections": ["story-s", "story-script"]},
            ],
        })
    assert caught.value.existing_id == first
    release.set()
    wait_until(lambda: mgr.get(first).state is TaskState.DONE)


def test_same_game_tasks_queue_in_start_order():
    """同游戏第二个任务停在 pending,前一个结束后才开跑。"""
    release = threading.Event()
    started = []

    def runner(payload, on_progress, should_cancel):
        started.append(payload["groups"][0])
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    first = mgr.start({"game": "tskx", "groups": ["a"]})
    second = mgr.start({"game": "tskx", "groups": ["b"]})
    wait_until(lambda: mgr.get(first).state is TaskState.RUNNING)
    assert mgr.get(second).state is TaskState.PENDING
    assert started == ["a"]

    release.set()
    wait_until(lambda: all(
        mgr.get(tid).state is TaskState.DONE for tid in (first, second)
    ))
    assert started == ["a", "b"]


def test_pending_task_cancel_skips_runner():
    """排队中的任务取消后不再执行,直接进入 cancelled。"""
    release = threading.Event()
    started = []

    def runner(payload, on_progress, should_cancel):
        started.append(payload["groups"][0])
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    first = mgr.start({"game": "tskx", "groups": ["a"]})
    second = mgr.start({"game": "tskx", "groups": ["b"]})
    wait_until(lambda: mgr.get(first).state is TaskState.RUNNING)
    assert mgr.get(second).state is TaskState.PENDING
    assert mgr.cancel(second) is True
    wait_until(lambda: mgr.get(second).state is TaskState.CANCELLED)

    release.set()
    wait_until(lambda: mgr.get(first).state is TaskState.DONE)
    assert started == ["a"]


def test_user_task_preempts_background_task_same_game():
    """用户任务提交时取消同游戏后台任务,不再被长更新压在 pending。"""
    started = []
    background_cancelled = threading.Event()

    def runner(payload, on_progress, should_cancel):
        group = payload["groups"][0]
        started.append(group)
        if group == "auto":
            while not should_cancel():
                time.sleep(0.01)
            background_cancelled.set()
            raise Cancelled()
        return "g0001"

    mgr = TaskManager(runner)
    auto = mgr.start({"game": "tskx", "groups": ["auto"]}, background=True)
    wait_until(lambda: mgr.get(auto).state is TaskState.RUNNING)
    user = mgr.start({"game": "tskx", "groups": ["user"]})
    wait_until(lambda: mgr.get(user).state is TaskState.DONE)
    wait_until(lambda: mgr.get(auto).state is TaskState.CANCELLED)
    assert background_cancelled.is_set()
    assert started == ["auto", "user"]


def test_different_games_run_without_queueing_each_other():
    """排队只限同一游戏;不同游戏仍可同时进入 running。"""
    release = threading.Event()

    def runner(payload, on_progress, should_cancel):
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    first = mgr.start({"game": "tskx", "groups": ["a"]})
    second = mgr.start({"game": "dotabyss", "groups": ["b"]})
    wait_until(lambda: all(
        mgr.get(tid).state is TaskState.RUNNING for tid in (first, second)
    ))
    release.set()
    wait_until(lambda: all(
        mgr.get(tid).state is TaskState.DONE for tid in (first, second)
    ))


def test_duplicate_scope_is_allowed_after_task_finishes():
    """终态任务不挡新任务:同样的范围下载完还可以再检查一次。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    first = mgr.start({"game": "tskx", "kinds": ["icon"]})
    wait_until(lambda: mgr.get(first).state is TaskState.DONE)
    second = mgr.start({"game": "tskx", "kinds": ["icon"]})
    wait_until(lambda: mgr.get(second).state is TaskState.DONE)
    assert second != first


def test_prune_finished_keeps_fresh_records_and_notifies_journal():
    """保留期内的终态任务不因同一游戏条数过多而清理。"""
    calls = []

    def runner(payload, on_progress, should_cancel):
        return "g0001"

    mgr = TaskManager(
        runner,
        on_prune=lambda removed, remaining: calls.append((removed, remaining)),
        finished_retention=3600,
    )
    ids = [
        mgr.start({"game": "tskx", "groups": [str(index)]})
        for index in range(12)
    ]
    wait_until(lambda: all(mgr.get(tid).state is TaskState.DONE for tid in ids))
    removed = mgr.prune_finished()
    assert removed == []
    assert [record.id for record in mgr.list()] == ids
    assert calls == []


def test_prune_finished_removes_expired_latest_record(monkeypatch):
    """即使是某游戏最新的终态记录,过期后也会按日期清理。"""
    mgr = TaskManager(
        lambda payload, on_progress, should_cancel: "g0001",
    )
    tid = mgr.start({"game": "tskx", "groups": ["latest"]})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 8 * 24 * 3600)
    assert [record.id for record in mgr.prune_finished()] == [tid]


def test_prune_finished_treats_bad_timestamp_as_expired():
    """终态任务时间戳损坏时按过期清理。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    with mgr._lock:
        mgr._records[tid] = dataclasses.replace(mgr._records[tid], ended_at="invalid")
    assert [record.id for record in mgr.prune_finished()] == [tid]


def test_prune_never_removes_active_tasks():
    """仍在跑的任务即使超过保留时长也不能被清掉。"""
    release = threading.Event()

    def runner(payload, on_progress, should_cancel):
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner, finished_retention=0)
    tid = mgr.start({"game": "tskx"})
    assert mgr.prune_finished(retention_seconds=0) == []
    assert mgr.get(tid).state in (TaskState.PENDING, TaskState.RUNNING)
    release.set()
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)


def test_progress_percent_never_goes_backwards():
    """阶段切换让百分比回落时,任务快照保留更高的值(失败任务不被补成 100)。"""
    def runner(payload, on_progress, should_cancel):
        on_progress(ProgressEvent("download", 5, 5, "done", percent=65.0))
        on_progress(ProgressEvent("select", 0, 1, "next", percent=0.0))
        raise RuntimeError("boom")

    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.FAILED)
    progress = mgr.get(tid).progress
    assert progress is not None
    assert progress.percent == 65.0


def test_successful_task_finishes_at_100_percent():
    """成功任务以 100 收尾,不因最后没有清理动作停在 publish 的 99。"""
    def runner(payload, on_progress, should_cancel):
        on_progress(ProgressEvent("publish", 1, 1, "已发布", percent=99.0))
        return "g0001"

    mgr = TaskManager(runner)
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    progress = mgr.get(tid).progress
    assert progress is not None
    assert progress.percent == 100.0


def test_default_retention_is_seven_days(monkeypatch):
    """终态任务默认保留 7 天;6 天内保留、超过 7 天清理。"""
    assert DEFAULT_RETENTION_SECONDS == 7 * 24 * 3600
    mgr = TaskManager(
        lambda payload, on_progress, should_cancel: "g0001"
    )
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 6 * 24 * 3600)
    assert mgr.prune_finished() == []
    monkeypatch.setattr(time, "time", lambda: now + 8 * 24 * 3600)
    assert [record.id for record in mgr.prune_finished()] == [tid]
    assert mgr.list() == []


def test_set_retention_changes_runtime_behavior(monkeypatch):
    """运行时改保留期立即影响下一次清理,不必重建 TaskManager。"""
    mgr = TaskManager(
        lambda payload, on_progress, should_cancel: "g0001",
        finished_retention=30 * 24 * 3600,
    )
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 8 * 24 * 3600)
    assert mgr.prune_finished() == []
    mgr.set_retention(24 * 3600)
    assert mgr.retention_seconds == 24 * 3600
    assert [record.id for record in mgr.prune_finished()] == [tid]


def test_set_retention_is_thread_safe():
    """并发改期与读取不抛异常,最终值属于某个写入方。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    values = [3600 * (index + 1) for index in range(20)]
    threads = [
        threading.Thread(target=mgr.set_retention, args=(value,)) for value in values
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert mgr.retention_seconds in values


def test_blocked_queue_refuses_start_until_unblocked():
    """冻结期间新任务直接 TaskBlocked;解冻后同一管理器恢复接受任务。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    mgr.set_blocked("库迁移中")
    assert mgr.blocked_reason == "库迁移中"
    with pytest.raises(TaskBlocked, match="库迁移中"):
        mgr.start({"game": "tskx"})
    mgr.set_blocked(None)
    assert mgr.blocked_reason is None
    tid = mgr.start({"game": "tskx"})
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)


def test_has_active_tasks_tracks_pending_and_finished():
    """活动任务判定只覆盖 pending/running,终态任务不算。"""
    entered, release = threading.Event(), threading.Event()

    def runner(payload, on_progress, should_cancel):
        entered.set()
        release.wait(5)
        return "g0001"

    mgr = TaskManager(runner)
    assert mgr.has_active_tasks() is False
    tid = mgr.start({"game": "tskx"})
    assert entered.wait(5) is True
    assert mgr.has_active_tasks() is True
    release.set()
    wait_until(lambda: mgr.get(tid).state is TaskState.DONE)
    assert mgr.has_active_tasks() is False


def test_set_blocked_rejects_empty_reason():
    """冻结必须带可读原因;空串/空白不静默当作解冻。"""
    mgr = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    for value in ("", "   "):
        with pytest.raises(ValueError):
            mgr.set_blocked(value)
    assert mgr.blocked_reason is None


def test_wire_exposes_percent_and_bytes():
    """总百分比与下载字节出现在线上形状里;没有字节的进度不带假字段。"""
    event = ProgressEvent(
        "download", 2, 4, "b.bundle", percent=34.0,
        bytes_done=1024, bytes_total=4096,
    )
    wire = TaskRecord(
        "i", "tskx", {}, TaskState.RUNNING, event, None, None, "t", None
    ).to_wire()
    assert wire["progress"]["percent"] == 34.0
    assert wire["progress"]["bytesDone"] == 1024
    assert wire["progress"]["bytesTotal"] == 4096
    plain = ProgressEvent("merge", 1, 1, "合并")
    assert "percent" not in TaskRecord(
        "i", "tskx", {}, TaskState.RUNNING, plain, None, None, "t", None
    ).to_wire()["progress"]
