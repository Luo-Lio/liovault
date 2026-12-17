"""任务日志用例("重启后标记中断")。"""

import json

from collector.tasks import TaskManager
from host.task_journal import (
    INTERRUPTED_MESSAGE,
    TaskJournal,
    load_journal,
    prune_history,
)


def _record(task_id: str, game: str, ended_at: str, *, state: str = "done") -> dict:
    """构造一条最小任务历史记录。

    Args:
        task_id: 任务 id。
        game: 游戏 id。
        ended_at: 结束时间(UTC ISO8601)。
        state: 线上状态。

    Returns:
        dict: ``to_wire`` 形状的字典。
    """
    return {
        "id": task_id,
        "state": state,
        "game": game,
        "scope": {},
        "progress": None,
        "error": None,
        "generation": None,
        "started_at": ended_at,
        "ended_at": ended_at,
    }


def test_append_and_reload_roundtrip(tmp_path):
    """快照逐行落盘,读回按启动序还原。"""
    journal = TaskJournal(tmp_path / "tasks.jsonl")
    journal.append({"id": "a", "state": "done", "game": "tskx", "scope": {}, "progress": None,
                    "error": None, "generation": "g1", "startedAt": "t1", "endedAt": "t2"})
    journal.append({"id": "b", "state": "failed", "game": "tskx", "scope": {}, "progress": None,
                    "error": "boom", "generation": None, "startedAt": "t3", "endedAt": "t4"})
    records = load_journal(tmp_path / "tasks.jsonl")
    assert [r["id"] for r in records] == ["a", "b"]
    assert records[0]["state"] == "done"
    assert records[1]["error"] == "boom"


def test_open_tasks_marked_interrupted_on_reload(tmp_path):
    """上一进程的 pending/running 读回时改标 failed + 中断原因;终态原样。"""
    path = tmp_path / "tasks.jsonl"
    lines = [
        {"id": "a", "state": "running", "game": "tskx", "scope": {}, "progress": None,
         "error": None, "generation": None, "startedAt": "t1", "endedAt": None},
        {"id": "b", "state": "pending", "game": "tskx", "scope": {}, "progress": None,
         "error": None, "generation": None, "startedAt": "t2", "endedAt": None},
        {"id": "c", "state": "done", "game": "tskx", "scope": {}, "progress": None,
         "error": None, "generation": "g9", "startedAt": "t3", "endedAt": "t4"},
    ]
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
    records = {r["id"]: r for r in load_journal(path)}
    assert records["a"]["state"] == "failed"
    assert records["a"]["error"] == INTERRUPTED_MESSAGE
    assert records["b"]["state"] == "failed"
    assert records["c"]["state"] == "done"  # 终态不动
    assert records["a"]["endedAt"]


def test_interrupted_task_also_fills_ended_at(tmp_path):
    """被中断的任务写 ended_at;旧记录 ended_at 为 null 时用 endedAt 补齐。"""
    path = tmp_path / "tasks.jsonl"
    lines = [
        {"id": "a", "state": "running", "game": "tskx", "scope": {}, "progress": None,
         "error": None, "generation": None, "started_at": "t1", "ended_at": None},
        {"id": "b", "state": "done", "game": "tskx", "scope": {}, "progress": None,
         "error": None, "generation": None, "started_at": "t2", "ended_at": None,
         "endedAt": "t4"},
    ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    records = {r["id"]: r for r in load_journal(path)}
    assert records["a"]["state"] == "failed"
    assert records["a"]["ended_at"]
    assert records["a"]["ended_at"] == records["a"]["endedAt"]
    assert records["b"]["ended_at"] == "t4"


def test_corrupt_lines_and_missing_file(tmp_path):
    """坏行跳过、空文件/缺文件为空列表 —— 崩溃留下的半行不毁整个历史。"""
    path = tmp_path / "tasks.jsonl"
    path.write_text('{"id":"a","state":"done"}\nnot-json\n{"id":"b"}\n\n{"id":"c","state":"running"}\n', encoding="utf-8")
    records = load_journal(path)
    assert [r["id"] for r in records] == ["a", "c"]  # b 缺 state 也保留(默认对象),not-json 跳过
    assert load_journal(tmp_path / "missing.jsonl") == []


def test_rewrite_replaces_log_atomically(tmp_path):
    """压缩任务日志只保留给定快照,旧行不再回来;临时文件不残留。"""
    path = tmp_path / "tasks.jsonl"
    journal = TaskJournal(path)
    for index in range(5):
        journal.append({
            "id": f"task-{index}", "state": "done", "game": "tskx", "scope": {},
            "progress": None, "error": None, "generation": None,
            "started_at": f"t{index}", "ended_at": f"t{index + 1}",
        })

    kept = [
        {"id": "task-3", "state": "done", "game": "tskx", "scope": {},
         "progress": None, "error": None, "generation": None,
         "started_at": "t3", "ended_at": "t4"},
        {"id": "task-4", "state": "failed", "game": "tskx", "scope": {},
         "progress": None, "error": "boom", "generation": None,
         "started_at": "t4", "ended_at": "t5"},
    ]
    journal.rewrite(kept)

    records = load_journal(path)
    assert [record["id"] for record in records] == ["task-3", "task-4"]
    assert records[1]["error"] == "boom"
    assert not list(tmp_path.glob("tasks.jsonl.*"))
    # 压缩后还能继续追加。
    journal.append({
        "id": "task-5", "state": "done", "game": "tskx", "scope": {},
        "progress": None, "error": None, "generation": None,
        "started_at": "t5", "ended_at": "t6",
    })
    assert [record["id"] for record in load_journal(path)][-1] == "task-5"


def test_prune_history_uses_retention_days_without_count_floor():
    """历史严格按保留期清理,不为每个游戏保留条数保底。"""
    records = [
        _record(f"tskx-{index}", "tskx", f"2026-01-01T00:00:{index:02d}Z")
        for index in range(10)
    ] + [
        _record(f"dotabyss-{index}", "dotabyss", f"2026-01-01T00:00:{index:02d}Z")
        for index in range(10)
    ]
    kept = prune_history(
        records,
        retention_seconds=7 * 24 * 3600,
        now=1767225600.0,  # 2026-01-01T00:00:00Z + 0;下面用远大于保留期的时间
    )
    assert [doc["id"] for doc in kept] == [f"tskx-{index}" for index in range(10)] + [
        f"dotabyss-{index}" for index in range(10)
    ]
    kept = prune_history(
        records,
        retention_seconds=7 * 24 * 3600,
        now=1767225600.0 + 100 * 24 * 3600,
    )
    assert kept == []


def test_prune_history_keeps_recent_and_active_records():
    """6 天内的记录保留,超过 7 天的终态删除,活动任务一律保留。"""
    records = [
        _record("old", "tskx", "2026-01-01T00:00:00Z"),
        _record("recent", "tskx", "2026-01-04T00:00:00Z"),
        _record("running", "tskx", "2026-01-01T00:00:00Z", state="running"),
    ]
    kept = prune_history(
        records,
        retention_seconds=7 * 24 * 3600,
        now=1767225600.0 + 9 * 24 * 3600,
    )
    assert [doc["id"] for doc in kept] == ["recent", "running"]


def test_prune_history_treats_bad_timestamps_as_stale():
    """没有可解析时间戳的终态记录无法证明在保留期内,按过期处理。"""
    records = [
        _record("bad", "tskx", "not-a-timestamp"),
        _record("good", "tskx", "2026-01-10T00:00:00Z"),
    ]
    kept = prune_history(
        records,
        retention_seconds=7 * 24 * 3600,
        keep_per_game=0,
        now=1767225600.0 + 10 * 24 * 3600,
    )
    assert [doc["id"] for doc in kept] == ["good"]


def test_launcher_prunes_and_rewrites_journal_on_startup(tmp_path, repo_root, monkeypatch):
    """启动读回超过保留期的历史后全部清理,并把压缩结果写回 tasks.jsonl。"""
    from host import launcher as launcher_module
    from host.settings import Settings

    path = tmp_path / "tasks.jsonl"
    journal = TaskJournal(path)
    journal.rewrite([
        _record(f"tskx-{index}", "tskx", f"2026-01-01T00:00:{index:02d}Z")
        for index in range(10)
    ] + [
        _record(f"dotabyss-{index}", "dotabyss", f"2026-01-01T00:00:{index:02d}Z")
        for index in range(10)
    ])
    monkeypatch.setattr(launcher_module, "TaskJournal", lambda: TaskJournal(path))
    # 必须显式读临时日志:load_journal(None) 会落到真实用户数据目录。
    monkeypatch.setattr(
        launcher_module, "load_journal", lambda path=None: load_journal(tmp_path / "tasks.jsonl")
    )

    launcher = launcher_module.Launcher(
        tmp_path / "new-library",
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(port=0),
    )
    try:
        assert launcher._history == []
        assert load_journal(path) == []
    finally:
        launcher.stop()


def test_manager_feeds_journal_and_survives_errors(tmp_path):
    """TaskManager 的 on_record 落盘每次变化;回调抛异常不影响状态机。"""
    path = tmp_path / "tasks.jsonl"
    journal = TaskJournal(path)
    manager = TaskManager(lambda payload, on_progress, should_cancel: "g0001", on_record=journal.append)
    task_id = manager.start({"game": "tskx"})
    import time
    deadline = time.time() + 5
    while manager.get(task_id).state.value != "done" and time.time() < deadline:
        time.sleep(0.01)
    assert manager.get(task_id).state.value == "done"
    records = load_journal(path)
    final = [r for r in records if r["id"] == task_id]
    assert final and final[-1]["state"] == "done"

    def boom(wire):
        raise RuntimeError("disk full")

    stubborn = TaskManager(lambda payload, on_progress, should_cancel: "g0001", on_record=boom)
    other = stubborn.start({"game": "tskx"})
    while stubborn.get(other).state.value != "done" and time.time() < deadline:
        time.sleep(0.01)
    assert stubborn.get(other).state.value == "done"  # 落盘失败不拖垮任务


def test_api_lists_history_with_live_tasks(tmp_path, repo_root):
    """/api/tasks 合并历史(前)与本进程活任务(后),单任务也能查历史。"""
    import json as json_module

    from host.server import LibraryHost

    history = [
        {"id": "old-1", "state": "failed", "game": "tskx", "scope": {}, "progress": None,
         "error": INTERRUPTED_MESSAGE, "generation": None, "startedAt": "t1", "endedAt": "t2"},
    ]
    host = LibraryHost(
        tmp_path, repo_root / "viewer", games_root=repo_root / "games",
        tasks=TaskManager(lambda p, o, s: "g0001"), allowed_games={"tskx"},
        task_history=history,
    )
    host.start()
    try:
        from tests.helpers import get

        doc = json_module.loads(get(host, "/api/tasks").body)
        assert [t["id"] for t in doc["tasks"][:1]] == ["old-1"]
        assert get(host, "/api/tasks/old-1").status == 200
        assert get(host, "/api/tasks/missing").status == 404
    finally:
        host.stop()
