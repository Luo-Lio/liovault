"""安全修复服务与 HTTP 接口的回归测试。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from collector.tasks import TaskManager
from host.repair import RepairError, RepairService
from host.server import LibraryHost
from host.settings import Settings
from tests.helpers import get, post


def _manifest(plugin_id: str, *, viewer: str = "viewer") -> dict:
    """构造可被插件管理器解析的最小 plugin.json。"""
    return {
        "schema": 1,
        "id": plugin_id,
        "name": plugin_id,
        "version": "1.0.0",
        "apiVersion": 1,
        "minAppVersion": "0.0.1",
        "entry": f"games.{plugin_id}.module:MODULE",
        "game": "game.json",
        "viewer": viewer,
    }


def _write_manifest(root: Path, plugin_id: str, *, viewer: str = "viewer") -> None:
    """在插件目录写入一份最小清单。"""
    (root / "plugin.json").write_text(
        json.dumps(_manifest(plugin_id, viewer=viewer)), encoding="utf-8"
    )


def _make_service(
    storage: Path,
    library: Path,
    plugins: Path,
    *,
    tasks: TaskManager | None = None,
    on_save=None,
    on_refresh=None,
) -> tuple[RepairService, dict[str, Settings], list[Settings]]:
    """构造隔离于真实存储根的 RepairService。"""
    settings_holder = {
        "current": Settings(storage_root=str(storage), library_root=str(library))
    }
    saved: list[Settings] = []

    def save_settings(settings: Settings) -> None:
        """记录并应用测试设置快照。"""
        saved.append(settings)
        settings_holder["current"] = settings
        if on_save is not None:
            on_save(settings)

    service = RepairService(
        get_settings=lambda: settings_holder["current"],
        save_settings=save_settings,
        plugins_root=lambda: plugins,
        plugin_refresh=on_refresh or (lambda: None),
        tasks_provider=lambda: tasks,
        library_root_provider=lambda: library,
    )
    return service, settings_holder, saved


def _library_marker(root: Path) -> None:
    """建立只含资源库标记的测试库。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "library.json").write_text(
        '{"schema":1,"library_id":"0123456789abcdef0123456789abcdef"}',
        encoding="utf-8",
    )


def test_status_reports_missing_layout_and_invalid_installed_plugins(tmp_path: Path):
    """状态只读列出缺失布局、插件清单、game 元数据与 viewer 问题。"""
    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = tmp_path / "library"
    _library_marker(library)

    no_manifest = plugins / "no-manifest"
    no_manifest.mkdir()
    (no_manifest / "payload.bin").write_bytes(b"keep")

    malformed = plugins / "malformed"
    malformed.mkdir()
    (malformed / "plugin.json").write_text("{", encoding="utf-8")

    missing_game = plugins / "missing_game"
    missing_game.mkdir()
    _write_manifest(missing_game, "missing_game")
    (missing_game / "viewer").mkdir()

    missing_viewer = plugins / "missing_viewer"
    missing_viewer.mkdir()
    _write_manifest(missing_viewer, "missing_viewer")
    (missing_viewer / "game.json").write_text("{}", encoding="utf-8")

    service, _settings, _saved = _make_service(storage, library, plugins)
    before = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    status = service.status()
    after = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))

    assert before == after
    assert status["storageExists"] is True
    assert status["storageWritable"] is True
    assert status["libraryExists"] is True
    assert status["libraryIsLibrary"] is True
    assert status["layout"] == {
        "data": False,
        "plugins": True,
        "updates": False,
        "libraryRoot": False,
    }
    by_id = {plugin["id"]: plugin for plugin in status["plugins"]}
    assert by_id["no-manifest"]["problems"] == ["缺少 plugin.json"]
    assert "不可解析" in by_id["malformed"]["problems"][0]
    assert "game.json" in by_id["missing_game"]["problems"][0]
    assert "viewer" in by_id["missing_viewer"]["problems"][0]
    assert status["problems"]


def test_run_repairs_layout_cleans_only_staging_and_quarantines_bad_plugin(
    tmp_path: Path,
):
    """补齐存储布局并隔离坏插件，库资源和非暂存目录保持原样。"""
    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = storage / "library-root"
    _library_marker(library)
    sentinel = library / "assets" / "keep.bin"
    sentinel.parent.mkdir()
    sentinel.write_bytes(b"library data")

    broken = plugins / "broken"
    broken.mkdir()
    preserved = broken / "payload.bin"
    preserved.write_bytes(b"plugin data")

    staging = storage / ".liovault-migrating"
    staging.mkdir()
    (staging / "partial.bin").write_bytes(b"temporary")
    unrelated = storage / "unrelated"
    unrelated.mkdir()
    (unrelated / "keep.bin").write_bytes(b"unrelated")

    tasks = TaskManager(lambda _payload, _progress, _cancel: "g0001")
    refreshed: list[bool] = []
    service, settings_holder, saved = _make_service(
        storage,
        library,
        plugins,
        tasks=tasks,
        on_refresh=lambda: refreshed.append(True),
    )
    result = service.run("repair")

    assert result["ok"] is True
    assert result["restartRequired"] is False
    assert result["problems"] == []
    assert saved == []
    assert all((storage / name).is_dir() for name in ("data", "plugins", "updates", "library-root"))
    assert not staging.exists()
    assert (unrelated / "keep.bin").read_bytes() == b"unrelated"
    assert sentinel.read_bytes() == b"library data"
    quarantined = list(plugins.glob("broken.broken-*"))
    assert len(quarantined) == 1
    assert (quarantined[0] / "payload.bin").read_bytes() == b"plugin data"
    assert any("重新安装" in action for action in result["actions"])
    assert settings_holder["current"].library_root == str(library)
    assert tasks.blocked_reason is None
    assert refreshed == [True]


def test_run_resets_bad_storage_pointer_and_keeps_existing_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """坏存储根改指首次启动默认值，完好的库指针与文件不变并要求重启。"""
    from host import repair as repair_module

    storage_file = tmp_path / "storage-file"
    storage_file.write_text("not a directory", encoding="utf-8")
    default_storage = tmp_path / "default-storage"
    existing_library = tmp_path / "existing-library"
    _library_marker(existing_library)
    sentinel = existing_library / "asset.bin"
    sentinel.write_bytes(b"preserve")
    plugins = storage_file / "plugins"
    tasks = TaskManager(lambda _payload, _progress, _cancel: "g0001")
    service, settings_holder, saved = _make_service(
        storage_file, existing_library, plugins, tasks=tasks
    )
    monkeypatch.setattr(repair_module, "default_storage_root", lambda: default_storage)

    result = service.run("repair")

    assert result["restartRequired"] is True
    assert result["problems"] == []
    assert settings_holder["current"].storage_root == str(default_storage)
    assert settings_holder["current"].library_root == str(existing_library)
    assert len(saved) == 1
    assert sentinel.read_bytes() == b"preserve"
    assert tasks.blocked_reason is not None
    assert "重启" in tasks.blocked_reason


def test_run_uses_existing_default_library_when_configured_library_is_missing(
    tmp_path: Path,
):
    """缺失库指针转向新存储根已有的资源库，不覆盖其内容。"""
    storage = tmp_path / "storage"
    library = storage / "missing-library"
    installed_library = storage / "library-root"
    _library_marker(installed_library)
    sentinel = installed_library / "asset.bin"
    sentinel.write_bytes(b"existing library")
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    (storage / "data").mkdir()
    (storage / "updates").mkdir()

    service, settings_holder, saved = _make_service(storage, library, plugins)
    result = service.run("repair")

    assert result["restartRequired"] is True
    assert settings_holder["current"].library_root == str(installed_library)
    assert len(saved) == 1
    assert sentinel.read_bytes() == b"existing library"
    assert result["problems"] == []


def test_run_refuses_active_tasks_and_unfreezes_queue(tmp_path: Path):
    """活动任务触发 409，队列恢复接收任务且修复写步骤未运行。"""
    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = storage / "library-root"
    _library_marker(library)
    entered = threading.Event()
    release = threading.Event()

    def runner(_payload, _progress, _cancel):
        """保持任务运行，供修复检查活动状态。"""
        entered.set()
        release.wait(5)
        return "g0001"

    tasks = TaskManager(runner)
    refreshed: list[bool] = []
    service, _settings, _saved = _make_service(
        storage,
        library,
        plugins,
        tasks=tasks,
        on_refresh=lambda: refreshed.append(True),
    )
    task_id = tasks.start({"game": "tskx"})
    try:
        assert entered.wait(2)
        with pytest.raises(RepairError) as raised:
            service.run("repair")
        assert raised.value.status == 409
        assert tasks.blocked_reason is None
        assert refreshed == []
        assert not (storage / "data").exists()
    finally:
        release.set()
    deadline = time.monotonic() + 2
    while tasks.get(task_id).state.value in ("pending", "running"):
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_run_rejects_invalid_confirmation_without_writes(tmp_path: Path):
    """确认值错误返回 400，布局和插件目录不变。"""
    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = tmp_path / "library"
    _library_marker(library)
    service, _settings, saved = _make_service(storage, library, plugins)

    with pytest.raises(RepairError) as raised:
        service.run("yes")

    assert raised.value.status == 400
    assert not (storage / "data").exists()
    assert saved == []


def test_launcher_attaches_repair_service_to_host(tmp_path: Path, repo_root: Path, monkeypatch):
    """Launcher 将与插件管理器、任务队列共用回调的修复服务挂到 host。"""
    from host import launcher as launcher_module

    storage = tmp_path / "storage"
    storage.mkdir()
    library = storage / "library-root"
    _library_marker(library)
    broken = storage / "plugins" / "broken"
    broken.mkdir(parents=True)
    (broken / "payload.bin").write_bytes(b"preserve")
    monkeypatch.setattr(launcher_module, "writable_root", lambda: storage)
    launcher = launcher_module.Launcher(
        library,
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(storage_root=str(storage), library_root=str(library)),
    )
    refreshed: list[bool] = []
    monkeypatch.setattr(launcher._plugins, "refresh", lambda: refreshed.append(True))
    try:
        assert launcher._host.repair is launcher._repair
        assert launcher._host.repair.status()["storageRoot"] == str(storage)
        result = launcher._repair.run("repair")
        assert result["restartRequired"] is False
        assert refreshed == [True]
        quarantined = list((storage / "plugins").glob("broken.broken-*"))
        assert len(quarantined) == 1
        assert (quarantined[0] / "payload.bin").read_bytes() == b"preserve"
    finally:
        launcher.stop()


@pytest.fixture
def repair_api_host(tmp_path: Path, repo_root: Path):
    """启动一个未装配其他后台子系统的最小 API host。"""
    host = LibraryHost(
        tmp_path / "library",
        repo_root / "viewer",
        games_root=repo_root / "games",
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


def test_repair_api_returns_503_when_service_is_not_assembled(repair_api_host):
    """未装配 RepairService 的 endpoint 明确返回 503。"""
    assert get(repair_api_host, "/api/repair/status").status == 503
    response = post(repair_api_host, "/api/repair/run", {"confirm": "repair"})
    assert response.status == 503


def test_repair_api_maps_invalid_confirmation_to_400(
    repair_api_host, tmp_path: Path
):
    """已装配服务时错误确认值从 API 映射为 400。"""
    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = tmp_path / "library"
    _library_marker(library)
    service, _settings, _saved = _make_service(storage, library, plugins)
    repair_api_host.repair = service

    status = get(repair_api_host, "/api/repair/status")
    response = post(repair_api_host, "/api/repair/run", {"confirm": "no"})

    assert status.status == 200
    status_doc = json.loads(status.body)
    assert set(status_doc) == {
        "storageRoot",
        "storageExists",
        "storageWritable",
        "libraryRoot",
        "libraryExists",
        "libraryIsLibrary",
        "layout",
        "plugins",
        "problems",
    }
    assert set(status_doc["layout"]) == {"data", "plugins", "updates", "libraryRoot"}
    assert response.status == 400
    assert json.loads(response.body)["ok"] is False


def test_repair_api_maps_active_tasks_to_409(repair_api_host, tmp_path: Path):
    """有活动任务时 run API 返回 409，并恢复原队列状态。"""
    class ActiveTasks:
        """模拟 TaskManager 的冻结与活动任务接口。"""

        blocked_reason = None

        def set_blocked(self, reason):
            """记录当前冻结原因。"""
            self.blocked_reason = reason

        def has_active_tasks(self):
            """固定报告有活动任务。"""
            return True

    storage = tmp_path / "storage"
    plugins = storage / "plugins"
    plugins.mkdir(parents=True)
    library = tmp_path / "library"
    _library_marker(library)
    tasks = ActiveTasks()
    service, _settings, _saved = _make_service(
        storage, library, plugins, tasks=tasks
    )
    repair_api_host.repair = service

    response = post(repair_api_host, "/api/repair/run", {"confirm": "repair"})

    assert response.status == 409
    assert json.loads(response.body)["ok"] is False
    assert tasks.blocked_reason is None


def test_repair_api_rejects_remote_requests_before_auth(repair_api_host, monkeypatch):
    """非本机 status/run 请求在认证前都得到 403。"""
    from host.server import _RequestHandler

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda _self: False)

    assert get(repair_api_host, "/api/repair/status").status == 403
    assert post(repair_api_host, "/api/repair/run", {"confirm": "repair"}).status == 403
