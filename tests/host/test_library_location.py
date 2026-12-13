"""库位置服务:位置查询、迁移、接管与失败边界。

全部路径落在 pytest 临时目录;用例不读真实设置、不碰真实库。迁移/接管的
``switch_root`` 回调由用例替换成记录器,只验证服务层行为;同一端口活切换由
``test_launcher.py`` 的端到端用例覆盖。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from collector.tasks import TaskBlocked, TaskManager, TaskState
from host.library_location import (
    HEADROOM_BYTES,
    LibraryLocationError,
    LibraryLocationService,
)
from host.server import LibraryHost
from tests.helpers import get, post, wait_until

LIBRARY_ID = "0123456789abcdef0123456789abcdef"
OTHER_LIBRARY_ID = "fedcba9876543210fedcba9876543210"


def _write_library_mark(root: Path, library_id: str = LIBRARY_ID) -> None:
    """写一份合法 ``library.json``(目录不存在时一并创建)。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "library.json").write_text(
        json.dumps({"schema": 1, "library_id": library_id}),
        encoding="utf-8",
    )


def _write_manifest(root: Path) -> None:
    """写一份空库 ``manifest.json``(schema 1)。"""
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [],
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def source_library(tmp_path: Path) -> Path:
    """一座带目录、清单与文件的小库(迁移源)。"""
    root = tmp_path / "source-library"
    _write_library_mark(root)
    _write_manifest(root)
    index = root / "tskx" / "index"
    index.mkdir(parents=True)
    (index / "g0001.json").write_text('{"schema":1}', encoding="utf-8")
    (root / "assets").mkdir()
    (root / "assets" / "probe.bin").write_bytes(b"x" * 4096)
    return root


def _make_storage_tree(tmp_path: Path) -> tuple[Path, Path]:
    """创建四个迁移根各含小文件的存储目录。"""
    storage = tmp_path / "old-storage"
    library = storage / "library-root"
    _write_library_mark(library)
    (library / "story").mkdir()
    (library / "story" / "entry.json").write_text("story", encoding="utf-8")
    for name, relative, contents in (
        ("data", "cache/item.bin", b"data"),
        ("plugins", "demo/plugin.py", b"plugin"),
        ("updates", "app/update.zip", b"update"),
    ):
        path = storage / name / relative
        path.parent.mkdir(parents=True)
        path.write_bytes(contents)
    return storage, library


def _make_service(
    root: Path,
    switched: list[Path] | None = None,
    *,
    size_ttl: float = 0.0,
    tasks_provider=None,
    storage_root: Path | None = None,
    save_storage_migration=None,
):
    """构造服务与可读的当前根容器(``switch_root`` 记录并更新容器)。"""
    switched = switched if switched is not None else []
    holder = {"root": Path(root)}

    def switch(target: Path) -> None:
        switched.append(Path(target))
        holder["root"] = Path(target)

    service = LibraryLocationService(
        current_root=lambda: holder["root"],
        switch_root=switch,
        current_storage_root=(
            (lambda: Path(storage_root)) if storage_root is not None else None
        ),
        save_storage_migration=save_storage_migration,
        tasks_provider=tasks_provider,
        size_ttl=size_ttl,
    )
    return service, holder, switched


# --- 查询 ---------------------------------------------------------------------


def test_location_reports_path_size_free_space_and_library_id(source_library: Path):
    """位置文档带路径、占用、可用空间、可写与库身份。"""
    service, _holder, _switched = _make_service(source_library)
    doc = service.location()
    assert doc["path"] == str(source_library)
    assert doc["exists"] is True
    assert doc["isLibrary"] is True
    assert doc["libraryId"] == LIBRARY_ID
    assert doc["writable"] is True
    assert doc["freeBytes"] > 0
    expected = sum(
        path.stat().st_size for path in source_library.rglob("*") if path.is_file()
    )
    assert doc["libraryBytes"] == expected


def test_library_bytes_are_cached_and_refreshable(source_library: Path):
    """TTL 内不重复遍历;``refresh=True`` 立刻重新统计。"""
    service, _holder, _switched = _make_service(source_library, size_ttl=3600)
    before = service.library_bytes()
    (source_library / "later.bin").write_bytes(b"y" * 123)
    assert service.library_bytes() == before
    assert service.library_bytes(refresh=True) == before + 123


def test_location_handles_missing_root(tmp_path: Path):
    """库目录不存在时如实报告,不抛错、不假装有空库。"""
    service, _holder, _switched = _make_service(tmp_path / "missing")
    doc = service.location()
    assert doc["path"] == str(tmp_path / "missing")
    assert doc["exists"] is False
    assert doc["libraryBytes"] == 0
    assert doc["isLibrary"] is False
    assert doc["libraryId"] is None
    assert doc["writable"] is False
    assert doc["freeBytes"] > 0


def test_storage_bytes_counts_only_migrated_roots(tmp_path: Path):
    """存储占用覆盖四个迁移目录,忽略存储根中的其它内容。"""
    storage = tmp_path / "storage"
    library = storage / "library-root"
    _write_library_mark(library)
    (storage / "data").mkdir()
    (storage / "data" / "cache.bin").write_bytes(b"d" * 17)
    (storage / "plugins").mkdir()
    (storage / "plugins" / "plugin.bin").write_bytes(b"p" * 23)
    (storage / "updates").mkdir()
    (storage / "updates" / "update.bin").write_bytes(b"u" * 29)
    (storage / "unmanaged.bin").write_bytes(b"x" * 100)

    service, _holder, _switched = _make_service(
        library, storage_root=storage
    )
    doc = service.location()
    expected = sum(
        path.stat().st_size
        for root in (library, storage / "data", storage / "plugins", storage / "updates")
        for path in root.rglob("*")
        if path.is_file()
    )
    assert doc["storageRoot"] == str(storage)
    assert doc["storageBytes"] == expected


def test_storage_bytes_excludes_library_outside_storage_root(tmp_path: Path):
    """外置库不计入存储根容量,库目录本身仍由 libraryBytes 统计。"""
    storage = tmp_path / "storage"
    external_library = tmp_path / "external-library"
    _write_library_mark(external_library)
    (storage / "data").mkdir(parents=True)
    (storage / "data" / "cache.bin").write_bytes(b"d" * 17)
    service, _holder, _switched = _make_service(
        external_library, storage_root=storage
    )
    doc = service.location()
    assert doc["libraryBytes"] > doc["storageBytes"]
    assert doc["storageBytes"] == 17


# --- 迁移 ---------------------------------------------------------------------


def test_migrate_copies_everything_and_switches(source_library: Path, tmp_path: Path):
    """后台复制完成校验后调用切换;文件内容与字节数一致。"""
    target = tmp_path / "migrated"
    service, holder, switched = _make_service(source_library)
    snapshot = service.start_migrate(str(target))
    assert snapshot["state"] == "running"
    assert snapshot["kind"] == "migrate"
    assert snapshot["source"] == str(source_library)
    assert snapshot["target"] == str(target)

    wait_until(lambda: service.job()["state"] == "done")
    job = service.job()
    assert job["error"] is None
    assert job["copiedFiles"] == job["totalFiles"] == 4
    assert job["copiedBytes"] == job["totalBytes"]
    assert job["finishedAt"]
    assert switched == [target]
    assert holder["root"] == target
    assert (target / "assets" / "probe.bin").read_bytes() == b"x" * 4096
    assert (target / "tskx" / "index" / "g0001.json").is_file()
    assert service.location()["libraryId"] == LIBRARY_ID


def test_migrate_rejects_invalid_targets(source_library: Path, tmp_path: Path):
    """绝对路径、空目录、非当前库/父/子:任一不满足都 400 且不登记任务。"""
    service, holder, _switched = _make_service(source_library)
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("x", encoding="utf-8")
    target_file = tmp_path / "target-file"
    target_file.write_text("x", encoding="utf-8")
    cases = [
        (None, "target"),
        ("", "target"),
        ("relative-target", "绝对路径"),
        (str(source_library), "当前库"),
        (str(source_library / "child"), "子目录"),
        (str(source_library.parent), "父目录"),
        (str(tmp_path / "missing-parent" / "target"), "父目录不存在"),
        (str(occupied), "必须为空"),
        (str(target_file), "不是目录"),
        (str(source_library / "nul\x00target"), "控制字符"),
    ]
    for value, fragment in cases:
        with pytest.raises(LibraryLocationError) as info:
            service.start_migrate(value)
        assert info.value.status == 400, value
        assert fragment in str(info.value), (value, str(info.value))
    assert service.job()["state"] == "idle"
    assert holder["root"] == source_library


def test_migrate_refuses_when_target_disk_is_full(
    source_library: Path, tmp_path: Path, monkeypatch
):
    """剩余空间不足时同步返回 507,不启动后台线程。"""
    service, holder, switched = _make_service(source_library)
    monkeypatch.setattr(
        "host.library_location.shutil.disk_usage",
        lambda path: SimpleNamespace(total=0, used=0, free=10),
    )
    with pytest.raises(LibraryLocationError) as info:
        service.start_migrate(str(tmp_path / "target"))
    assert info.value.status == 507
    assert "空间不足" in str(info.value)
    assert service.job()["state"] == "idle"
    assert holder["root"] == source_library
    assert switched == []


def test_migrate_copy_failure_keeps_old_library(
    source_library: Path, tmp_path: Path, monkeypatch
):
    """复制失败时任务落成 failed,不切换、不改源库。"""
    from host import library_location

    service, holder, switched = _make_service(source_library)
    real_copy = library_location._copy_file

    def failing_copy(source: Path, target: Path) -> None:
        raise OSError("disk write failed")

    monkeypatch.setattr(library_location, "_copy_file", failing_copy)
    try:
        service.start_migrate(str(tmp_path / "target"))
        wait_until(lambda: service.job()["state"] == "failed")
    finally:
        monkeypatch.setattr(library_location, "_copy_file", real_copy)
    job = service.job()
    assert "disk write failed" in job["error"]
    assert holder["root"] == source_library
    assert switched == []
    assert (source_library / "assets" / "probe.bin").read_bytes() == b"x" * 4096


def test_storage_migrate_rejects_invalid_targets(tmp_path: Path):
    """存储目标必须绝对、与源互不包含,且只允许相关空目录。"""
    storage, library = _make_storage_tree(tmp_path)
    settings = {"storage_root": str(storage), "library_root": str(library)}

    def save_settings(new_storage: Path, new_library: Path | None) -> None:
        settings["storage_root"] = str(new_storage)
        if new_library is not None:
            settings["library_root"] = str(new_library)

    service, _holder, _switched = _make_service(
        library,
        storage_root=storage,
        save_storage_migration=save_settings,
    )
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("keep", encoding="utf-8")
    child_conflict = tmp_path / "child-conflict"
    (child_conflict / "data").mkdir(parents=True)
    (child_conflict / "data" / "keep.txt").write_text("keep", encoding="utf-8")
    cases = [
        ("relative-target", "绝对路径"),
        (str(storage), "互相包含"),
        (str(storage.parent), "互相包含"),
        (str(storage / "nested"), "互相包含"),
        (str(occupied), "目标目录必须为空"),
        (str(child_conflict), "目标子目录必须为空"),
    ]
    for target, fragment in cases:
        with pytest.raises(LibraryLocationError) as info:
            service.start_storage_migrate(target)
        assert info.value.status == 400
        assert fragment in str(info.value)
    assert service.job()["state"] == "idle"
    assert settings == {"storage_root": str(storage), "library_root": str(library)}


def test_storage_migrate_copies_tree_updates_settings_and_requires_restart(
    tmp_path: Path, monkeypatch
):
    """复制所有存储目录,保留旧树与运行根,成功后写设置并保持任务冻结。"""
    storage, library = _make_storage_tree(tmp_path)
    target = tmp_path / "new-storage"
    settings = {"storage_root": str(storage), "library_root": str(library)}
    original_files = {
        path.relative_to(storage): path.read_bytes()
        for path in storage.rglob("*")
        if path.is_file()
    }
    tasks = TaskManager(lambda payload, on_progress, should_cancel: "g0001")

    def save_settings(new_storage: Path, new_library: Path | None) -> None:
        settings["storage_root"] = str(new_storage)
        if new_library is not None:
            settings["library_root"] = str(new_library)

    service, holder, _switched = _make_service(
        library,
        tasks_provider=lambda: tasks,
        storage_root=storage,
        save_storage_migration=save_settings,
    )
    monkeypatch.setattr(
        service, "_free_bytes_at", lambda _path: HEADROOM_BYTES + 1024
    )

    snapshot = service.start_storage_migrate(str(target))
    assert snapshot["state"] == "running"
    assert snapshot["kind"] == "storage-migrate"
    assert snapshot["totalFiles"] == len(original_files)
    wait_until(lambda: service.job()["state"] == "done")

    job = service.job()
    assert job["restartRequired"] is True
    assert job["copiedFiles"] == job["totalFiles"] == len(original_files)
    assert job["copiedBytes"] == job["totalBytes"]
    assert settings == {
        "storage_root": str(target),
        "library_root": str(target / "library-root"),
    }
    assert holder["root"] == library
    assert tasks.blocked_reason is not None
    assert "重启" in tasks.blocked_reason
    for relative, contents in original_files.items():
        assert (storage / relative).read_bytes() == contents
        assert (target / relative).read_bytes() == contents


def test_storage_migrate_copy_failure_preserves_settings_and_unblocks(
    tmp_path: Path, monkeypatch
):
    """复制异常时不改设置或运行根,后台任务失败并解冻队列。"""
    from host import library_location

    storage, library = _make_storage_tree(tmp_path)
    target = tmp_path / "failed-storage"
    settings = {"storage_root": str(storage), "library_root": str(library)}
    original_settings = dict(settings)
    tasks = TaskManager(lambda payload, on_progress, should_cancel: "g0001")

    def save_settings(new_storage: Path, new_library: Path | None) -> None:
        settings["storage_root"] = str(new_storage)
        if new_library is not None:
            settings["library_root"] = str(new_library)

    def fail_copy(legacy, destination, progress=None):
        raise OSError("copy failed midway")

    service, holder, _switched = _make_service(
        library,
        tasks_provider=lambda: tasks,
        storage_root=storage,
        save_storage_migration=save_settings,
    )
    monkeypatch.setattr(
        service, "_free_bytes_at", lambda _path: HEADROOM_BYTES + 1024
    )
    monkeypatch.setattr(library_location, "migrate_legacy", fail_copy)

    service.start_storage_migrate(str(target))
    wait_until(lambda: service.job()["state"] == "failed")
    assert "copy failed midway" in service.job()["error"]
    assert settings == original_settings
    assert holder["root"] == library
    assert tasks.blocked_reason is None
    assert (library / "library.json").is_file()


def test_storage_migrate_refuses_active_download_task(tmp_path: Path, monkeypatch):
    """活动下载存在时返回 409,任务队列解冻且旧存储根不变。"""
    storage, library = _make_storage_tree(tmp_path)
    target = tmp_path / "busy-storage"
    entered, release = threading.Event(), threading.Event()

    def runner(payload, on_progress, should_cancel):
        entered.set()
        release.wait(10)
        return "g0001"

    tasks = TaskManager(runner)
    service, holder, _switched = _make_service(
        library,
        tasks_provider=lambda: tasks,
        storage_root=storage,
        save_storage_migration=lambda new_storage, new_library: None,
    )
    monkeypatch.setattr(
        service, "_free_bytes_at", lambda _path: HEADROOM_BYTES + 1024
    )
    task_id = tasks.start({"game": "tskx"})
    try:
        assert entered.wait(10)
        with pytest.raises(LibraryLocationError) as info:
            service.start_storage_migrate(str(target))
        assert info.value.status == 409
        assert "下载任务" in str(info.value)
        assert service.job()["state"] == "failed"
        assert tasks.blocked_reason is None
        assert holder["root"] == library
    finally:
        release.set()
    wait_until(lambda: tasks.get(task_id).state is TaskState.DONE)


def test_storage_migrate_requires_headroom_and_injected_callbacks(
    tmp_path: Path, monkeypatch
):
    """迁移需要完整空间余量;未装配迁移回调时明确返回 503。"""
    storage, library = _make_storage_tree(tmp_path)
    service, _holder, _switched = _make_service(
        library,
        storage_root=storage,
        save_storage_migration=lambda new_storage, new_library: None,
    )
    monkeypatch.setattr(service, "_free_bytes_at", lambda _path: HEADROOM_BYTES - 1)
    with pytest.raises(LibraryLocationError) as info:
        service.start_storage_migrate(str(tmp_path / "too-small"))
    assert info.value.status == 507
    assert service.job()["state"] == "idle"

    unavailable, _holder, _switched = _make_service(library)
    with pytest.raises(LibraryLocationError) as info:
        unavailable.start_storage_migrate(str(tmp_path / "unavailable"))
    assert info.value.status == 503


def test_storage_migrate_rejects_running_library_migration(tmp_path: Path, monkeypatch):
    """库迁移运行期间存储根迁移也返回 409。"""
    from host import library_location

    storage, library = _make_storage_tree(tmp_path)
    service, _holder, _switched = _make_service(
        library,
        storage_root=storage,
        save_storage_migration=lambda new_storage, new_library: None,
    )
    real_copy = library_location._copy_file
    started, release = threading.Event(), threading.Event()

    def blocking_copy(source: Path, destination: Path) -> None:
        started.set()
        assert release.wait(10)
        real_copy(source, destination)

    monkeypatch.setattr(library_location, "_copy_file", blocking_copy)
    try:
        service.start_migrate(str(tmp_path / "library-copy"))
        assert started.wait(10)
        with pytest.raises(LibraryLocationError) as info:
            service.start_storage_migrate(str(tmp_path / "storage-copy"))
        assert info.value.status == 409
        release.set()
        wait_until(lambda: service.job()["state"] == "done")
    finally:
        release.set()


def test_storage_migrate_keeps_external_library_setting(tmp_path: Path, monkeypatch):
    """存储根迁移不复制外置库,也不改其 libraryRoot 设置。"""
    storage, _pinned_library = _make_storage_tree(tmp_path)
    external_library = tmp_path / "external-library"
    _write_library_mark(external_library)
    (external_library / "outside.bin").write_bytes(b"outside")
    target = tmp_path / "new-storage"
    settings = {
        "storage_root": str(storage),
        "library_root": str(external_library),
    }

    def save_settings(new_storage: Path, new_library: Path | None) -> None:
        settings["storage_root"] = str(new_storage)
        if new_library is not None:
            settings["library_root"] = str(new_library)

    service, holder, _switched = _make_service(
        external_library,
        storage_root=storage,
        save_storage_migration=save_settings,
    )
    monkeypatch.setattr(
        service, "_free_bytes_at", lambda _path: HEADROOM_BYTES + 1024
    )
    service.start_storage_migrate(str(target))
    wait_until(lambda: service.job()["state"] == "done")
    assert settings == {
        "storage_root": str(target),
        "library_root": str(external_library),
    }
    assert (target / "library-root").exists() is False
    assert (external_library / "outside.bin").read_bytes() == b"outside"
    assert holder["root"] == external_library


def test_second_job_is_rejected_while_one_is_running(
    source_library: Path, tmp_path: Path, monkeypatch
):
    """同一时刻只允许一个迁移/接管任务;进行中再提交 409。"""
    from host import library_location

    service, _holder, _switched = _make_service(source_library)
    real_copy = library_location._copy_file
    started = threading.Event()
    release = threading.Event()

    def blocking_copy(source: Path, target: Path) -> None:
        started.set()
        assert release.wait(10)
        real_copy(source, target)

    monkeypatch.setattr(library_location, "_copy_file", blocking_copy)
    try:
        service.start_migrate(str(tmp_path / "first"))
        assert started.wait(10)
        with pytest.raises(LibraryLocationError) as info:
            service.start_migrate(str(tmp_path / "second"))
        assert info.value.status == 409
        with pytest.raises(LibraryLocationError) as info:
            service.start_adopt(str(tmp_path / "first"))
        assert info.value.status == 409
        release.set()
        wait_until(lambda: service.job()["state"] == "done")
    finally:
        release.set()


def test_migrate_refuses_while_download_task_runs(
    source_library: Path, tmp_path: Path
):
    """有 pending/running 下载任务时拒绝迁移,旧库继续服务,队列随后解冻。"""
    entered, release = threading.Event(), threading.Event()

    def runner(payload, on_progress, should_cancel):
        entered.set()
        release.wait(10)
        return "g0001"

    tasks = TaskManager(runner)
    service, holder, switched = _make_service(
        source_library, tasks_provider=lambda: tasks
    )
    task_id = tasks.start({"game": "tskx"})
    try:
        assert entered.wait(10) is True
        with pytest.raises(LibraryLocationError) as info:
            service.start_migrate(str(tmp_path / "target"))
        assert info.value.status == 409
        assert "下载任务" in str(info.value)
        assert service.job()["state"] == "failed"
        assert holder["root"] == source_library
        assert switched == []
        assert tasks.blocked_reason is None
    finally:
        release.set()
    wait_until(lambda: tasks.get(task_id).state is TaskState.DONE)


def test_migrate_freezes_new_tasks_until_finished(
    source_library: Path, tmp_path: Path, monkeypatch
):
    """复制期间新任务被冻结,迁移完成后恢复;不靠重启进程。"""
    from host import library_location

    tasks = TaskManager(lambda payload, on_progress, should_cancel: "g0001")
    service, _holder, _switched = _make_service(
        source_library, tasks_provider=lambda: tasks
    )
    real_copy = library_location._copy_file
    started, release = threading.Event(), threading.Event()

    def blocking_copy(source: Path, target: Path) -> None:
        started.set()
        assert release.wait(10)
        real_copy(source, target)

    monkeypatch.setattr(library_location, "_copy_file", blocking_copy)
    try:
        service.start_migrate(str(tmp_path / "target"))
        assert started.wait(10) is True
        assert tasks.blocked_reason is not None
        with pytest.raises(TaskBlocked):
            tasks.start({"game": "aoharu"})
        release.set()
        wait_until(lambda: service.job()["state"] == "done")
    finally:
        release.set()
    assert tasks.blocked_reason is None
    task_id = tasks.start({"game": "aoharu"})
    wait_until(lambda: tasks.get(task_id).state is TaskState.DONE)


def test_migrate_rejects_reparse_point(
    source_library: Path, tmp_path: Path, monkeypatch
):
    """目标本身是链接/reparse point 时拒绝,不跟随。"""
    target = tmp_path / "junction-target"
    target.mkdir()
    service, holder, switched = _make_service(source_library)
    monkeypatch.setattr(
        "host.library_location._is_reparse_point",
        lambda path: Path(path) == target,
    )
    with pytest.raises(LibraryLocationError) as info:
        service.start_migrate(str(target))
    assert info.value.status == 400
    assert "reparse" in str(info.value)
    assert holder["root"] == source_library
    assert switched == []


@pytest.mark.skipif(os.name != "nt", reason="junction 只在 Windows 上创建")
def test_migrate_rejects_real_junction(source_library: Path, tmp_path: Path):
    """真实 junction 被识别为 reparse point(不是普通空目录)。"""
    real = tmp_path / "real-directory"
    real.mkdir()
    link = tmp_path / "junction"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(real)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip("无法创建 junction: " + (result.stderr or result.stdout).strip())
    try:
        service, holder, switched = _make_service(source_library)
        with pytest.raises(LibraryLocationError) as info:
            service.start_migrate(str(link))
        assert info.value.status == 400
        assert "reparse" in str(info.value)
        assert holder["root"] == source_library
        assert switched == []
    finally:
        os.rmdir(link)


# --- 接管 ---------------------------------------------------------------------


def test_adopt_switches_to_existing_library(tmp_path: Path):
    """接管只校验并切换,不复制、不读取该目录里的任务或凭证。"""
    current = tmp_path / "current"
    _write_library_mark(current, OTHER_LIBRARY_ID)
    adopted = tmp_path / "adopted"
    _write_library_mark(adopted, LIBRARY_ID)
    service, holder, switched = _make_service(current)
    snapshot = service.start_adopt(str(adopted))
    assert snapshot["kind"] == "adopt"
    wait_until(lambda: service.job()["state"] == "done")
    assert switched == [adopted]
    assert holder["root"] == adopted
    assert sorted(path.name for path in adopted.iterdir()) == ["library.json"]
    assert service.location()["libraryId"] == LIBRARY_ID


def test_adopt_rejects_non_library_and_related_paths(
    source_library: Path, tmp_path: Path
):
    """不存在/非目录/无标记/标记损坏/当前库及其父子的目录都拒绝。"""
    service, holder, switched = _make_service(source_library)
    empty = tmp_path / "empty"
    empty.mkdir()
    plain_file = tmp_path / "plain.txt"
    plain_file.write_text("x", encoding="utf-8")
    corrupt = tmp_path / "corrupt"
    _write_library_mark(corrupt)
    (corrupt / "manifest.json").write_text("{broken", encoding="utf-8")

    cases = [
        (str(tmp_path / "missing"), 404, "不存在"),
        (str(plain_file), 400, "不是目录"),
        (str(empty), 400, "不是 LioVault 库"),
        (str(corrupt), 400, "manifest.json"),
        (str(source_library), 400, "已经是当前库"),
        (str(source_library / "child"), 400, "子目录"),
        (str(source_library.parent), 400, "父目录"),
        ("relative", 400, "绝对路径"),
    ]
    for value, status, fragment in cases:
        with pytest.raises(LibraryLocationError) as info:
            service.start_adopt(value)
        assert info.value.status == status, value
        assert fragment in str(info.value), (value, str(info.value))
    assert holder["root"] == source_library
    assert switched == []


@pytest.mark.skipif(os.name != "nt", reason="系统文件打开方式只在 Windows 上验证")
def test_open_location_uses_system_opener(source_library: Path, monkeypatch):
    """``open_location`` 调系统打开方式,且只传当前库根。"""
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    service, _holder, _switched = _make_service(source_library)
    service.open_location()
    assert opened == [str(source_library)]


def test_open_location_reports_missing_root(tmp_path: Path):
    """库目录不存在时 404。"""
    service, _holder, _switched = _make_service(tmp_path / "missing")
    with pytest.raises(LibraryLocationError) as info:
        service.open_location()
    assert info.value.status == 404


# --- HTTP 接口 -----------------------------------------------------------------


@pytest.fixture
def location_host(tmp_path: Path, repo_root: Path):
    """装配存储位置服务的本机服务(当前库为带标记的小库)。"""
    storage_root = tmp_path / "storage"
    current = storage_root / "library-root"
    _write_library_mark(current, OTHER_LIBRARY_ID)
    (storage_root / "data").mkdir(parents=True)
    (storage_root / "data" / "cache.bin").write_bytes(b"cache")
    switched: list[Path] = []
    holder = {
        "root": current,
        "storage": storage_root,
        "settings": {
            "storage_root": str(storage_root),
            "library_root": str(current),
        },
    }

    def switch(target: Path) -> None:
        switched.append(Path(target))
        holder["root"] = Path(target)

    def save_storage_migration(target: Path, library: Path | None) -> None:
        holder["settings"] = {
            "storage_root": str(target),
            "library_root": str(library) if library is not None else str(current),
        }

    service = LibraryLocationService(
        current_root=lambda: holder["root"],
        switch_root=switch,
        current_storage_root=lambda: holder["storage"],
        save_storage_migration=save_storage_migration,
        size_ttl=0,
    )
    host = LibraryHost(
        current,
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=TaskManager(lambda payload, on_progress, should_cancel: "g0001"),
        allowed_games={"tskx"},
        library_location=service,
    )
    host.start()
    try:
        yield host, holder, switched
    finally:
        host.stop()


def test_library_api_reports_location_and_idle_job(location_host):
    """两个查询端点返回位置文档与空闲任务文档。"""
    host, holder, _switched = location_host
    doc = json.loads(get(host, "/api/library/location").body)
    assert doc["path"] == str(holder["root"])
    assert doc["storageRoot"] == str(holder["storage"])
    assert doc["storageBytes"] >= len(b"cache")
    assert doc["libraryId"] == OTHER_LIBRARY_ID
    job = json.loads(get(host, "/api/library/job").body)
    assert job["state"] == "idle"
    assert job["kind"] is None
    assert job["restartRequired"] is False


def test_library_api_migrate_switches_after_copy(location_host, tmp_path: Path):
    """``POST /api/library/migrate`` 返回 202,复制完成后同一服务读新根。"""
    host, holder, switched = location_host
    target = tmp_path / "target"
    response = post(host, "/api/library/migrate", {"target": str(target)})
    assert response.status == 202
    assert json.loads(response.body)["state"] == "running"
    wait_until(
        lambda: json.loads(get(host, "/api/library/job").body)["state"] == "done"
    )
    assert switched == [target]
    assert holder["root"] == target
    location = json.loads(get(host, "/api/library/location").body)
    assert location["path"] == str(target)


def test_library_api_storage_migrate_copies_and_requires_restart(
    location_host, tmp_path: Path
):
    """存储根接口返回后台任务,完成后保存目标并保持旧服务根。"""
    host, holder, _switched = location_host
    original_library = holder["root"]
    target = tmp_path / "new-storage"
    response = post(host, "/api/library/storage-migrate", {"target": str(target)})
    assert response.status == 202
    assert json.loads(response.body)["kind"] == "storage-migrate"
    wait_until(
        lambda: json.loads(get(host, "/api/library/job").body)["state"] == "done"
    )
    job = json.loads(get(host, "/api/library/job").body)
    assert job["restartRequired"] is True
    assert holder["settings"] == {
        "storage_root": str(target),
        "library_root": str(target / "library-root"),
    }
    assert holder["root"] == original_library
    assert (original_library / "library.json").is_file()
    assert (target / "library-root" / "library.json").is_file()


def test_library_api_adopt_and_open(location_host, tmp_path: Path, monkeypatch):
    """接管走同一任务接口;open 调用系统打开方式。"""
    host, holder, switched = location_host
    adopted = tmp_path / "adopted"
    _write_library_mark(adopted, LIBRARY_ID)
    response = post(host, "/api/library/adopt", {"path": str(adopted)})
    assert response.status == 202
    wait_until(
        lambda: json.loads(get(host, "/api/library/job").body)["state"] == "done"
    )
    assert switched == [adopted]
    assert holder["root"] == adopted

    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    assert post(host, "/api/library/open", {}).status == 200
    assert opened == [str(adopted)]


def test_library_api_rejects_bad_requests(location_host):
    """缺参数、未知动作、方法不对都是 4xx,不启动任务。"""
    host, holder, _switched = location_host
    original_root = holder["root"]
    assert post(host, "/api/library/migrate", {}).status == 400
    assert post(host, "/api/library/storage-migrate", {}).status == 400
    assert post(host, "/api/library/adopt", {}).status == 400
    assert get(host, "/api/library/nope").status == 404
    assert get(host, "/api/library/migrate").status == 405
    assert get(host, "/api/library/storage-migrate").status == 405
    assert post(host, "/api/library/location", {}).status == 405
    job = json.loads(get(host, "/api/library/job").body)
    assert job["state"] == "idle"
    assert holder["root"] == original_root


def test_library_api_requires_local_client(location_host, monkeypatch):
    """局域网来源访问任意存储端点都是 403(先于凭证判定)。"""
    from host.server import _RequestHandler

    host, _holder, _switched = location_host
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    for method, path, body in (
        ("GET", "/api/library/location", None),
        ("GET", "/api/library/job", None),
        ("POST", "/api/library/migrate", {"target": "D:/x"}),
        ("POST", "/api/library/storage-migrate", {"target": "D:/x"}),
        ("POST", "/api/library/adopt", {"path": "D:/x"}),
        ("POST", "/api/library/open", {}),
    ):
        response = get(host, path) if method == "GET" else post(host, path, body)
        assert response.status == 403, (method, path, response.status)


def test_headroom_is_reserved_for_manifest_and_temp_files():
    """迁移空间校验在源字节之外保留固定余量。"""
    assert HEADROOM_BYTES == 512 * 1024 * 1024
