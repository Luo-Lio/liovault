"""日志与任务时间线 API 的本机来源与响应边界。"""

import json

import pytest

from collector.task_logs import TaskLogStore
from collector.tasks import TaskManager, TaskState
from host.server import LibraryHost, _RequestHandler
from tests.helpers import get, wait_until


@pytest.fixture
def log_api_host(tmp_path, repo_root):
    """临时服务装配任务 API 与可观察 limit 的日志 reader。"""
    reads = []

    def runner(payload, on_progress, should_cancel):
        return "g0001"

    def reader(limit):
        reads.append(limit)
        return [str(limit)]

    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=TaskManager(runner, log_store=TaskLogStore()),
        allowed_games={"tskx"},
        log_reader=reader,
    )
    host.start()
    try:
        yield host, reads
    finally:
        host.stop()


def test_logs_tail_accepts_valid_limits_and_defaults_invalid_values(log_api_host):
    """1 与 1000 合法，0、越界值和非数字均回退到 200。"""
    host, reads = log_api_host
    for query, expected in (
        ("limit=1", 1),
        ("limit=1000", 1000),
        ("limit=0", 200),
        ("limit=1001", 200),
        ("limit=abc", 200),
        ("limit=", 200),
    ):
        response = get(host, f"/api/logs/tail?{query}")
        assert response.status == 200
        assert json.loads(response.body) == {"lines": [str(expected)], "file": "liovault.log"}
    assert reads == [1, 1000, 200, 200, 200, 200]


def test_task_log_endpoint_returns_lines_and_unknown_id_is_404(log_api_host):
    """任务时间线 API 返回 id 与行数组，未知任务返回 404。"""
    host, _ = log_api_host
    task_id = host.tasks.start({"game": "tskx"})
    wait_until(lambda: host.tasks.get(task_id).state is TaskState.DONE)

    response = get(host, f"/api/tasks/{task_id}/log")
    assert response.status == 200
    body = json.loads(response.body)
    assert body["id"] == task_id
    assert body["lines"][-1].endswith(" 任务完成")
    assert get(host, "/api/tasks/unknown/log").status == 404


def test_task_log_for_history_task_returns_empty_lines(tmp_path, repo_root):
    """历史任务仍被列出时，日志端点返回空时间线而不是 404。"""
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=TaskManager(lambda payload, on_progress, should_cancel: "g0001"),
        task_history=[{"id": "old-task", "game": "tskx", "state": "failed"}],
    )
    host.start()
    try:
        response = get(host, "/api/tasks/old-task/log")
        assert response.status == 200
        assert json.loads(response.body) == {"id": "old-task", "lines": []}
        assert get(host, "/api/tasks/missing/log").status == 404
    finally:
        host.stop()


def test_log_endpoints_reject_nonlocal_clients(log_api_host, monkeypatch):
    """无凭证的局域网来源访问日志与任务时间线一律 401。"""
    host, _ = log_api_host
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)

    assert get(host, "/api/logs/tail").status == 401
    assert get(host, "/api/tasks/unknown/log").status == 401


def test_logs_tail_without_reader_returns_empty_lines(tmp_path, repo_root):
    """未装配任务与 log_reader 时，日志端点仍返回空态，其它 API 保持关闭。"""
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
    )
    host.start()
    try:
        response = get(host, "/api/logs/tail")
        assert response.status == 200
        assert json.loads(response.body) == {"lines": [], "file": "liovault.log"}
        assert get(host, "/api/tasks").status == 404
    finally:
        host.stop()
