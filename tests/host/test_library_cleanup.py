"""残留资源清理服务与 HTTP 接口测试。"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import pytest

from collector.tasks import TaskManager, TaskState
from core.library import schema
from core.library.cleanup import CLEANUP_KEEP_INDEX
from core.library.locks import game_collection_lock
from core.library.writer import GenerationWriter
from host import library_cleanup as cleanup_module
from host import stats as stats_module
from host.library_cleanup import (
    CLEANUP_BLOCK_REASON,
    LibraryCleanupError,
    LibraryCleanupService,
)
from host.library_location import LibraryLocationError, LibraryLocationService
from host.server import LibraryHost
from tests.helpers import get, post, wait_until


def _stub_runner(payload, on_progress, should_cancel) -> str:
    """立即返回假代际 id 的 runner。"""
    return "g0001"


def _publish(
    root: Path,
    generation: str,
    names: list[tuple[str, bytes]],
    *,
    game: str = "tskx",
):
    """写入并提交一份包含指定资产的版本化索引。"""
    writer = GenerationWriter(root, game, generation)
    files = [
        writer.add_file("bg", "texture", name, payload)
        for name, payload in names
    ]
    entries = [
        schema.IndexEntry(
            f"key-{library_file.path}",
            "bg",
            "group",
            [],
            [library_file],
            [],
            [],
            True,
            {},
        )
        for library_file in files
    ]
    index = writer.write_index(schema.SourceRef("v1", "hash"), entries)
    writer.commit(index)
    writer.materialize_derived()
    return index


def _publish_generations(
    root: Path, game: str = "tskx", count: int = 6
) -> None:
    """发布 count 个依次递增的代际，每个代际各带一份独有资产。"""
    for number in range(1, count + 1):
        _publish(
            root,
            f"g{number:04d}",
            [(f"asset-{number}.png", f"payload-{number}".encode())],
            game=game,
        )


def _make_service(
    root: Path,
    *,
    tasks: TaskManager | None = None,
    changed: list[bool] | None = None,
) -> LibraryCleanupService:
    """构造以临时目录为当前库根的清理服务。"""
    return LibraryCleanupService(
        current_root=lambda: root,
        tasks_provider=(lambda: tasks) if tasks is not None else None,
        on_library_changed=(
            (lambda: changed.append(True)) if changed is not None else None
        ),
    )


def _wait_done(service: LibraryCleanupService) -> dict:
    """等待清理任务到达 done 并返回快照。"""
    wait_until(lambda: service.job()["state"] == "done", timeout=10)
    return service.job()


def test_service_scans_and_cleans_residual_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """扫描预览每个游戏与库级残留，确认后清理并刷新缓存。"""
    _publish_generations(tmp_path, count=6)
    (tmp_path / ".staging" / "old").mkdir(parents=True)
    (tmp_path / ".staging" / "old" / "stray.bin").write_bytes(b"stray")
    root_temp = tmp_path / ".manifest.json.abc123.tmp"
    root_temp.write_bytes(b"temp")
    tasks = TaskManager(_stub_runner)
    changed: list[bool] = []
    forgotten: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        stats_module,
        "forget",
        lambda root, game: forgotten.append((Path(root), game)) or 0,
    )
    service = _make_service(tmp_path, tasks=tasks, changed=changed)

    snapshot = service.start_scan()

    assert snapshot["state"] == "running"
    assert snapshot["kind"] == "scan"
    job = _wait_done(service)
    scan = job["scan"]
    assert job["kind"] == "scan"
    assert job["error"] is None
    assert scan["keepIndex"] == CLEANUP_KEEP_INDEX == 3
    assert scan["hasWork"] is True
    row = next(item for item in scan["games"] if item["game"] == "tskx")
    assert row["kind"] == "installed"
    assert row["active"] == "g0006"
    assert row["status"] == "ready"
    assert row["hasWork"] is True
    assert row["recoverStaging"] is False
    assert row["counts"]["indexes"] == 2
    assert row["counts"]["assets"] == 2
    assert row["files"] == row["counts"]["indexes"] + row["counts"]["assets"]
    assert row["bytes"] > 0
    assert row["dirs"] == row["counts"]["dirs"] > 0
    library = scan["library"]
    assert library == {
        "status": "ready",
        "reason": None,
        "files": 2,
        "bytes": len(b"stray") + len(b"temp"),
        "dirs": 2,
        "hasWork": True,
    }
    assert scan["totalFiles"] == row["files"] + 2
    assert scan["totalBytes"] == row["bytes"] + library["bytes"]
    assert scan["totalDirs"] == row["dirs"] + 2
    assert tasks.blocked_reason is None
    assert changed == []
    assert forgotten == []

    snapshot = service.start_cleanup("cleanup")

    assert snapshot["state"] == "running"
    assert snapshot["kind"] == "cleanup"
    job = _wait_done(service)
    result = job["result"]
    assert job["error"] is None
    assert result["keepIndex"] == 3
    assert result["failedGames"] == 0
    assert result["skippedGames"] == 0
    game_row = next(item for item in result["games"] if item["game"] == "tskx")
    assert game_row["status"] == "done"
    assert game_row["reason"] is None
    assert game_row["removedFiles"] == row["files"]
    assert game_row["removedDirs"] == row["dirs"]
    assert game_row["freedBytes"] == row["bytes"]
    assert game_row["plannedFiles"] == row["files"]
    assert game_row["counts"] == row["counts"]
    assert result["library"] == {
        "status": "done",
        "reason": None,
        "removedFiles": 2,
        "removedDirs": 2,
        "freedBytes": library["bytes"],
    }
    assert result["removedFiles"] == scan["totalFiles"]
    assert result["removedDirs"] == scan["totalDirs"]
    assert result["freedBytes"] == scan["totalBytes"] > 0
    assert changed == [True]
    assert forgotten == [(tmp_path, "tskx")]
    assert tasks.blocked_reason is None
    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    assert not (tmp_path / "tskx" / "index" / "g0002.json").exists()
    for number in range(3, 7):
        assert (tmp_path / "tskx" / "index" / f"g{number:04d}.json").is_file()
    assert not (tmp_path / ".staging").exists()
    assert not root_temp.exists()

    with pytest.raises(LibraryCleanupError) as raised:
        service.start_cleanup("cleanup")
    assert raised.value.status == 409


def test_service_freezes_queue_during_scan_and_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """扫描运行中冻结新任务、拒绝并发任务，结束后只解除自己的冻结。"""
    _publish_generations(tmp_path, count=1)
    entered = threading.Event()
    release = threading.Event()
    original = cleanup_module.discover_cleanup_games

    def gated(root: Path):
        entered.set()
        assert release.wait(10)
        return original(root)

    monkeypatch.setattr(cleanup_module, "discover_cleanup_games", gated)
    tasks = TaskManager(_stub_runner)
    service = _make_service(tmp_path, tasks=tasks)

    service.start_scan()
    try:
        assert entered.wait(5) is True
        assert tasks.blocked_reason == CLEANUP_BLOCK_REASON
        with pytest.raises(LibraryCleanupError) as scan_error:
            service.start_scan()
        assert scan_error.value.status == 409
        with pytest.raises(LibraryCleanupError) as run_error:
            service.start_cleanup("cleanup")
        assert run_error.value.status == 409
        assert tasks.blocked_reason == CLEANUP_BLOCK_REASON
    finally:
        release.set()
    job = _wait_done(service)
    assert job["kind"] == "scan"
    assert tasks.blocked_reason is None


def test_service_refuses_when_queue_frozen_by_other_operation(tmp_path: Path):
    """任务队列已被其他操作冻结时返回 409，不覆盖原冻结原因。"""
    _publish_generations(tmp_path, count=1)
    tasks = TaskManager(_stub_runner)
    tasks.set_blocked("库迁移或接管进行中")
    service = _make_service(tmp_path, tasks=tasks)

    with pytest.raises(LibraryCleanupError) as raised:
        service.start_scan()

    assert raised.value.status == 409
    assert tasks.blocked_reason == "库迁移或接管进行中"
    assert service.job()["state"] == "idle"


def test_service_cleanup_freezes_queue_until_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """清理运行中同样冻结任务队列，完成后恢复。"""
    _publish_generations(tmp_path, count=6)
    tasks = TaskManager(_stub_runner)
    service = _make_service(tmp_path, tasks=tasks)
    service.start_scan()
    scan_job = _wait_done(service)
    assert scan_job["scan"]["hasWork"] is True

    entered = threading.Event()
    release = threading.Event()
    original = cleanup_module.plan_game_cleanup

    def gated(root: Path, game: str):
        entered.set()
        assert release.wait(10)
        return original(root, game)

    monkeypatch.setattr(cleanup_module, "plan_game_cleanup", gated)
    service.start_cleanup("cleanup")
    try:
        assert entered.wait(5) is True
        assert tasks.blocked_reason == CLEANUP_BLOCK_REASON
        with pytest.raises(LibraryCleanupError) as raised:
            service.start_scan()
        assert raised.value.status == 409
    finally:
        release.set()
    job = _wait_done(service)
    assert job["kind"] == "cleanup"
    assert tasks.blocked_reason is None


def test_service_skips_game_with_active_task_and_library(
    tmp_path: Path,
):
    """有活动任务的游戏标记 busy 并在清理时跳过，库级残留一并跳过。"""
    _publish_generations(tmp_path, count=6)
    _publish_generations(tmp_path, game="aoharu", count=6)
    staging = tmp_path / ".staging" / "old"
    staging.mkdir(parents=True)
    (staging / "stray.bin").write_bytes(b"stray")
    entered = threading.Event()
    release = threading.Event()

    def runner(_payload, _progress, _cancel):
        entered.set()
        assert release.wait(10)
        return "g0001"

    tasks = TaskManager(runner)
    task_id = tasks.start({"game": "tskx"})
    service = _make_service(tmp_path, tasks=tasks)
    try:
        assert entered.wait(5) is True
        service.start_scan()
        scan = _wait_done(service)["scan"]
        rows = {item["game"]: item for item in scan["games"]}
        assert rows["tskx"]["status"] == "busy"
        assert "活动任务" in rows["tskx"]["reason"]
        assert rows["tskx"]["files"] == 0 and rows["tskx"]["hasWork"] is False
        assert rows["aoharu"]["status"] == "ready"
        assert rows["aoharu"]["hasWork"] is True
        assert scan["library"]["status"] == "busy"
        assert scan["library"]["hasWork"] is False
        assert scan["hasWork"] is True

        service.start_cleanup("cleanup")
        result = _wait_done(service)["result"]
        result_rows = {item["game"]: item for item in result["games"]}
        assert result_rows["tskx"]["status"] == "skipped"
        assert "活动任务" in result_rows["tskx"]["reason"]
        assert result_rows["tskx"]["removedFiles"] == 0
        assert result_rows["aoharu"]["status"] == "done"
        assert result["skippedGames"] == 1
        assert result["failedGames"] == 0
        assert result["library"]["status"] == "skipped"
        assert result["library"]["removedFiles"] == 0
        assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
        assert not (tmp_path / "aoharu" / "index" / "g0001.json").exists()
        assert (staging / "stray.bin").is_file()
        assert tasks.blocked_reason is None
    finally:
        release.set()
    wait_until(lambda: tasks.get(task_id).state is TaskState.DONE, timeout=10)


def test_service_skips_locked_game_and_library_on_lock_conflict(tmp_path: Path):
    """游戏锁被其他任务占用时扫描标 busy、清理跳过并跳过库级清理。"""
    _publish_generations(tmp_path, count=6)
    _publish_generations(tmp_path, game="aoharu", count=6)
    staging = tmp_path / ".staging"
    staging.mkdir()
    (staging / "stray.bin").write_bytes(b"stray")
    service = _make_service(tmp_path, tasks=TaskManager(_stub_runner))

    with game_collection_lock(tmp_path, "aoharu"):
        service.start_scan()
        scan = _wait_done(service)["scan"]
        rows = {item["game"]: item for item in scan["games"]}
        assert rows["aoharu"]["status"] == "busy"
        assert "占用" in rows["aoharu"]["reason"]
        assert scan["library"]["status"] == "busy"
        service.start_cleanup("cleanup")
        result = _wait_done(service)["result"]

    result_rows = {item["game"]: item for item in result["games"]}
    assert result_rows["tskx"]["status"] == "done"
    assert result_rows["aoharu"]["status"] == "skipped"
    assert "占用" in result_rows["aoharu"]["reason"]
    assert result["skippedGames"] == 1
    assert result["library"]["status"] == "skipped"
    assert not (tmp_path / "tskx" / "index" / "g0001.json").exists()
    assert (tmp_path / "aoharu" / "index" / "g0001.json").is_file()
    assert (staging / "stray.bin").is_file()


def test_service_replans_inside_lock_before_cleaning(tmp_path: Path):
    """清理不信任扫描快照:扫描后新增的残留也会在锁内重算并清理。"""
    _publish_generations(tmp_path, count=6)
    service = _make_service(tmp_path)
    service.start_scan()
    scan = _wait_done(service)["scan"]
    assert scan["hasWork"] is True

    added_asset = tmp_path / "tskx" / "assets" / "other" / "or00" / "late.bin"
    added_asset.parent.mkdir(parents=True)
    added_asset.write_bytes(b"late asset")
    added_root_temp = tmp_path / ".late.tmp"
    added_root_temp.write_bytes(b"late temp")

    service.start_cleanup("cleanup")
    result = _wait_done(service)["result"]
    game_row = next(item for item in result["games"] if item["game"] == "tskx")
    assert game_row["status"] == "done"
    assert game_row["removedFiles"] == game_row["plannedFiles"] == scan["games"][0]["files"] + 1
    assert result["library"]["removedFiles"] == scan["library"]["files"] + 1
    assert result["removedFiles"] == scan["totalFiles"] + 2
    assert not added_asset.exists()
    assert not added_root_temp.exists()


def test_service_materializes_next_staging_and_counts_it(tmp_path: Path, monkeypatch):
    """匹配当前清单的 .next 在清理中物化，按暂存文件与目录计数且不释放字节。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    payload = b'{"kind":"derived"}'
    next_dir = tmp_path / "tskx" / ".next"
    target = next_dir / "derived" / "demo.json"
    target.parent.mkdir(parents=True)
    target.write_bytes(payload)
    marker = {
        "generation": "g0001",
        "index": "tskx/index/g0001.json",
        "files": {
            "derived/demo.json": {
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        },
        "remove": [],
    }
    (next_dir / ".transaction.json").write_text(
        json.dumps(marker), encoding="utf-8"
    )
    changed: list[bool] = []
    forgotten: list[tuple[Path, str]] = []
    monkeypatch.setattr(
        stats_module,
        "forget",
        lambda root, game: forgotten.append((Path(root), game)) or 0,
    )
    service = _make_service(tmp_path, changed=changed)

    service.start_scan()
    scan = _wait_done(service)["scan"]
    row = scan["games"][0]
    assert row["recoverStaging"] is True
    assert row["files"] == 2
    assert row["bytes"] == 0
    assert row["dirs"] == 2
    assert row["counts"]["staging"] == 2
    assert row["hasWork"] is True

    service.start_cleanup("cleanup")
    result = _wait_done(service)["result"]
    result_row = result["games"][0]
    assert result_row["status"] == "done"
    assert result_row["removedFiles"] == 2
    assert result_row["removedDirs"] == 2
    assert result_row["freedBytes"] == 0
    assert result["removedFiles"] == 2
    assert result["removedDirs"] == 2
    assert result["freedBytes"] == 0
    assert not next_dir.exists()
    assert (tmp_path / "tskx" / "derived" / "demo.json").read_bytes() == payload
    assert changed == [True]
    assert forgotten == [(tmp_path, "tskx")]


def test_service_scan_fails_on_corrupt_manifest(tmp_path: Path):
    """清单损坏时扫描任务进入 failed 并解除队列冻结。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [],
            }
        ),
        encoding="utf-8",
    )
    tasks = TaskManager(_stub_runner)
    service = _make_service(tmp_path, tasks=tasks)

    service.start_scan()

    wait_until(lambda: service.job()["state"] == "failed", timeout=10)
    job = service.job()
    assert job["error"]
    assert "清单" in job["error"]
    assert tasks.blocked_reason is None


def test_service_reports_library_error_without_failing_scan(tmp_path: Path):
    """库根暂存路径异常时记为库级错误行，游戏扫描结果仍可展示。"""
    _publish(tmp_path, "g0001", [("active.png", b"active")])
    (tmp_path / ".staging").write_bytes(b"not a directory")
    service = _make_service(tmp_path)

    service.start_scan()
    scan = _wait_done(service)["scan"]

    assert scan["games"][0]["status"] == "ready"
    assert scan["games"][0]["hasWork"] is False
    assert scan["library"]["status"] == "error"
    assert "库暂存路径不是普通目录" in scan["library"]["reason"]
    assert scan["library"]["hasWork"] is False
    assert scan["hasWork"] is False
    with pytest.raises(LibraryCleanupError) as raised:
        service.start_cleanup("cleanup")
    assert raised.value.status == 409
    assert (tmp_path / ".staging").read_bytes() == b"not a directory"


def test_service_rejects_stale_scan_after_library_root_switch(tmp_path: Path):
    """扫描后库位置切换时旧扫描失效，拒绝清理且新库保持原样。"""
    first = tmp_path / "first"
    second = tmp_path / "second"
    _publish_generations(first, count=6)
    _publish_generations(second, count=6)
    holder = {"root": first}
    service = LibraryCleanupService(current_root=lambda: holder["root"])
    service.start_scan()
    assert _wait_done(service)["scan"]["hasWork"] is True

    holder["root"] = second
    with pytest.raises(LibraryCleanupError) as raised:
        service.start_cleanup("cleanup")

    assert raised.value.status == 409
    assert "库位置" in str(raised.value)
    assert (second / "tskx" / "index" / "g0001.json").is_file()
    with pytest.raises(LibraryCleanupError) as again:
        service.start_cleanup("cleanup")
    assert again.value.status == 409


def test_service_reports_game_error_without_failing_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """单个游戏计划失败记入结果与失败数，任务本身仍为 done。"""
    _publish_generations(tmp_path, count=6)
    service = _make_service(tmp_path)
    service.start_scan()
    assert _wait_done(service)["scan"]["hasWork"] is True

    def fail_one(root: Path, game: str):
        raise cleanup_module.CleanupError("模拟游戏规划失败")

    monkeypatch.setattr(cleanup_module, "plan_game_cleanup", fail_one)
    service.start_cleanup("cleanup")
    job = _wait_done(service)
    result = job["result"]

    assert job["state"] == "done"
    assert result["failedGames"] == 1
    row = result["games"][0]
    assert row["status"] == "error"
    assert "模拟游戏规划失败" in row["reason"]
    assert row["removedFiles"] == 0
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()


def test_library_location_rejects_job_when_queue_is_frozen(tmp_path: Path):
    """存储位置服务在队列已被其他操作冻结时拒绝登记任务，不覆盖冻结原因。"""
    current = tmp_path / "current"
    current.mkdir()
    adopted = tmp_path / "adopted"
    adopted.mkdir()
    (adopted / "library.json").write_text(
        '{"schema":1,"library_id":"0123456789abcdef0123456789abcdef"}',
        encoding="utf-8",
    )
    tasks = TaskManager(_stub_runner)
    tasks.set_blocked(CLEANUP_BLOCK_REASON)
    service = LibraryLocationService(
        current_root=lambda: current,
        switch_root=lambda target: None,
        tasks_provider=lambda: tasks,
    )

    with pytest.raises(LibraryLocationError) as raised:
        service.start_adopt(str(adopted))

    assert raised.value.status == 409
    assert tasks.blocked_reason == CLEANUP_BLOCK_REASON
    assert service.job()["state"] == "idle"


def test_cleanup_api_absent_service_is_503_and_local_only(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
):
    """未装配清理服务时返回 503；非本机来源一律 403。"""
    host = LibraryHost(
        tmp_path / "library",
        repo_root / "viewer",
        games_root=repo_root / "games",
    )
    host.start()
    try:
        assert get(host, "/api/library/cleanup/job").status == 503
        assert post(host, "/api/library/cleanup/scan", {}).status == 503
        assert post(host, "/api/library/cleanup/run", {"confirm": "cleanup"}).status == 503

        from host.server import _RequestHandler

        monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
        for method, path, body in (
            ("GET", "/api/library/cleanup/job", None),
            ("POST", "/api/library/cleanup/scan", {}),
            ("POST", "/api/library/cleanup/run", {"confirm": "cleanup"}),
        ):
            response = get(host, path) if method == "GET" else post(host, path, body)
            assert response.status == 403, (method, path, response.status)
    finally:
        host.stop()


def test_cleanup_api_scan_run_and_persistence(
    tmp_path: Path, repo_root: Path
):
    """HTTP 扫描/清理状态流转：校验确认、消费扫描结果并保留可读取的任务快照。"""
    library = tmp_path / "library"
    _publish_generations(library, count=6)
    tasks = TaskManager(_stub_runner)
    host = LibraryHost(
        library,
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=tasks,
    )
    service = LibraryCleanupService(
        current_root=lambda: library,
        tasks_provider=lambda: tasks,
    )
    host.library_cleanup = service
    host.start()
    try:
        idle = json.loads(get(host, "/api/library/cleanup/job").body)
        assert idle == {
            "state": "idle",
            "kind": None,
            "startedAt": None,
            "finishedAt": None,
            "error": None,
            "scan": None,
            "result": None,
            "progress": None,
        }
        assert post(host, "/api/library/cleanup/scan", {"extra": 1}).status == 400
        assert post(host, "/api/library/cleanup/scan", b"[]").status == 400
        assert post(host, "/api/library/cleanup/scan", b"{").status == 400
        assert post(host, "/api/library/cleanup/run", {"confirm": "wrong"}).status == 400
        assert post(host, "/api/library/cleanup/run", {"confirm": "cleanup"}).status == 409
        assert get(host, "/api/library/cleanup/scan").status == 405
        assert post(host, "/api/library/cleanup/job", {}).status == 405
        assert get(host, "/api/library/cleanup/run").status == 405
        assert get(host, "/api/library/cleanup/nope").status == 404

        scan_response = post(host, "/api/library/cleanup/scan", b"")
        assert scan_response.status == 202
        assert json.loads(scan_response.body)["kind"] == "scan"
        wait_until(
            lambda: json.loads(get(host, "/api/library/cleanup/job").body)["state"]
            == "done"
        )
        scanned = json.loads(get(host, "/api/library/cleanup/job").body)["scan"]
        assert scanned["hasWork"] is True
        assert scanned["games"][0]["counts"]["indexes"] == 2

        wrong = post(host, "/api/library/cleanup/run", {"confirm": "wrong"})
        assert wrong.status == 400
        assert json.loads(get(host, "/api/library/cleanup/job").body)["state"] == "done"

        run_response = post(
            host, "/api/library/cleanup/run", {"confirm": "cleanup"}
        )
        assert run_response.status == 202
        assert json.loads(run_response.body)["kind"] == "cleanup"
        wait_until(
            lambda: json.loads(get(host, "/api/library/cleanup/job").body)["state"]
            == "done"
        )
        finished = json.loads(get(host, "/api/library/cleanup/job").body)
        assert finished["result"]["removedFiles"] == scanned["totalFiles"]
        assert finished["result"]["failedGames"] == 0
        assert not (library / "tskx" / "index" / "g0001.json").exists()
        assert finished["scan"]["scannedAt"] == scanned["scannedAt"]

        again = post(host, "/api/library/cleanup/run", {"confirm": "cleanup"})
        assert again.status == 409

        assert post(host, "/api/library/cleanup/scan", {}).status == 202
        wait_until(
            lambda: json.loads(get(host, "/api/library/cleanup/job").body)["state"]
            == "done"
        )
        empty_scan = json.loads(get(host, "/api/library/cleanup/job").body)["scan"]
        assert empty_scan["hasWork"] is False
        empty_run = post(host, "/api/library/cleanup/run", {"confirm": "cleanup"})
        assert empty_run.status == 409
    finally:
        host.stop()


def test_launcher_wires_cleanup_service(tmp_path: Path, repo_root: Path, monkeypatch):
    """Launcher 将清理服务挂到 host，并连接当前库根与位置缓存失效回调。"""
    from host import launcher as launcher_module
    from host.settings import Settings

    monkeypatch.setattr(launcher_module, "writable_root", lambda: tmp_path / "writable")
    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(port=0),
    )
    try:
        assert launcher._host.library_cleanup is launcher._cleanup
        assert launcher._cleanup.job()["state"] == "idle"
        assert launcher._cleanup._current_root() == launcher._host.library_root
        assert launcher._cleanup._on_library_changed is not None
    finally:
        launcher.stop()
