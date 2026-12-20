"""程序更新服务:检查、下载、安装准备与回滚准备。"""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import threading
import zipfile
from pathlib import Path

import pytest

from core import identity
from core import version as app_version
from core.update.release import ReleaseCandidate, UpdateAsset, UpdateRelease
from host.app_update import (
    _REQUIRED_SOURCE_FILES,
    AppUpdateError,
    AppUpdateService,
    _link_or_copy,
    _safe_extract_zip,
)


def _source_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _release_candidate(kind: str, payload: bytes, version: str = "0.2.0") -> ReleaseCandidate:
    asset = UpdateAsset(
        name="liovault-source.zip" if kind == "source" else "dsv.exe",
        sha256=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
    )
    release = UpdateRelease(
        version=version,
        notes="新增更新中心。\n\n修复回滚。",
        published_at="2026-11-13T00:00:00Z",
        destructive=False,
        min_version="0.1.0",
        assets={kind: asset},
        key_id="",
    )
    return ReleaseCandidate(
        release=release,
        tag=f"v{version}",
        html_url="https://github.com/example/repo/releases/tag/v0.2.0",
        published_at=release.published_at,
        asset_urls={kind: "https://example.test/package"},
    )


class _Response:
    def __init__(self, body: bytes):
        self._body = body
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._body[self._offset:]
        else:
            chunk = self._body[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, body: bytes):
        self.body = body
        self.urls = []

    def open(self, request, timeout=None):
        self.urls.append(getattr(request, "full_url", str(request)))
        return _Response(self.body)


def _make_source_install(tmp_path: Path) -> Path:
    root = tmp_path / "install" / "LioVault"
    for relative in _REQUIRED_SOURCE_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    return root


def _wait_download(service: AppUpdateService) -> None:
    thread = service._download_thread
    assert thread is not None
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_status_disabled_without_repo(tmp_path):
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="",
    )
    status = service.status()
    assert status["enabled"] is False
    assert status["state"] == "idle"
    assert status["currentVersion"] == "0.1.0"


def test_diagnostics_doc_reads_state_and_result(tmp_path):
    """诊断快照带出更新状态与上次结果,文件缺失时为 None。"""
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="",
    )
    assert service.diagnostics_doc() == {"state": None, "result": None}
    service.state_path.parent.mkdir(parents=True, exist_ok=True)
    service.state_path.write_text(
        json.dumps({"backup": {"path": "X"}}), encoding="utf-8"
    )
    service.result_path.write_text(
        json.dumps({"ok": False, "message": "失败"}), encoding="utf-8"
    )

    doc = service.diagnostics_doc()

    assert doc["state"] == {"backup": {"path": "X"}}
    assert doc["result"] == {"ok": False, "message": "失败"}


def test_repo_defaults_to_build_identity(tmp_path):
    """未显式注入时，更新源来自 core.identity.REPOSITORY。"""
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
    )
    assert service.repo() == identity.REPOSITORY


def test_check_download_and_install_source(tmp_path):
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(
        {relative: f"new {relative}".encode() for relative in _REQUIRED_SOURCE_FILES}
    )
    candidate = _release_candidate("source", payload)
    opener = _Opener(payload)
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=opener,
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: commands.append((command, kwargs)),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve"],
    )

    status = service.check()
    assert status["state"] == "available"
    assert status["release"]["version"] == "0.2.0"
    assert status["release"]["notes"].startswith("新增更新中心")
    assert status["repo"] == "example/repo"

    status = service.download()
    assert status["download"]["state"] == "downloading"
    _wait_download(service)
    status = service.status()
    assert status["download"]["state"] == "downloaded"
    assert status["download"]["done"] == len(payload)

    status = service.install("0.2.0")
    assert status["state"] == "installing"
    assert len(commands) == 1
    command, kwargs = commands[0]
    assert command[command.index("--mode") + 1] == "install"
    assert command[command.index("--kind") + 1] == "source"
    staged = Path(command[command.index("--staged") + 1])
    assert (staged / "collector" / "cli.py").read_text(encoding="utf-8").startswith("new")
    state = json.loads((tmp_path / "data" / "updates" / "state.json").read_text(encoding="utf-8"))
    assert state["backup"]["version"] == "0.1.0"
    assert Path(kwargs["cwd"]).is_absolute()


def test_install_restart_cwd_keeps_original_directory_inside_install(tmp_path, monkeypatch):
    """源码安装从安装目录内启动时，helper 重启仍回到原工作目录。"""
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(dict.fromkeys(_REQUIRED_SOURCE_FILES, b"new"))
    candidate = _release_candidate("source", payload)
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: commands.append((command, kwargs)),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve", "--library", "../library"],
    )
    monkeypatch.chdir(install_root)
    service.check()
    service.download()
    _wait_download(service)
    service.install("0.2.0")

    command, kwargs = commands[0]
    assert Path(command[command.index("--cwd") + 1]).resolve() == install_root.resolve()
    assert Path(kwargs["cwd"]).resolve() != install_root.resolve(), "helper 进程本身先移出安装目录"


def test_install_rejects_wrong_confirm_and_missing_download(tmp_path):
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(dict.fromkeys(_REQUIRED_SOURCE_FILES, b"x"))
    candidate = _release_candidate("source", payload)
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda *args, **kwargs: None,
    )
    service.check()
    with pytest.raises(AppUpdateError):
        service.install("0.2.0")  # 还没下载
    service.download()
    _wait_download(service)
    with pytest.raises(AppUpdateError):
        service.install("0.1.0")


def test_check_reports_same_version_as_current(tmp_path):
    candidate = _release_candidate("source", b"payload", version="0.1.0")
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="example/repo",
        release_fetcher=lambda *args, **kwargs: candidate,
    )
    assert service.check()["state"] == "current"


def test_background_check_runs_only_with_repo(tmp_path):
    candidate = _release_candidate("source", b"payload")
    done = threading.Event()
    seen = []

    def fetch(repo, *args, **kwargs):
        seen.append(repo)
        done.set()
        return candidate

    disabled = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="",
        release_fetcher=fetch,
    )
    disabled.start_background_check()
    assert disabled._check_thread is None
    assert seen == []

    service = AppUpdateService(
        data_root=tmp_path / "data2",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="example/repo",
        release_fetcher=fetch,
    )
    service.start_background_check()
    assert done.wait(5)
    assert seen == ["example/repo"]


def test_changing_repo_drops_previous_check_result(tmp_path):
    candidate = _release_candidate("source", b"payload")
    seen = []

    def fetch(repo, *args, **kwargs):
        seen.append(repo)
        return candidate

    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="example/one",
        release_fetcher=fetch,
    )
    assert service.check()["state"] == "available"

    service.repo_name = "example/two"
    status = service.status()
    assert status["repo"] == "example/two"
    assert status["release"] is None
    assert status["state"] == "idle"
    assert status["checkedAt"] is None

    # 新源需要重新检查，不能复用旧源的 TTL 缓存。
    assert service.check()["state"] == "available"
    assert seen == ["example/one", "example/two"]


def test_check_min_version_is_enforced(tmp_path):
    base = _release_candidate("source", b"payload")
    candidate = ReleaseCandidate(
        release=UpdateRelease(
            version=base.release.version,
            notes="",
            published_at="",
            destructive=False,
            min_version="0.2.0",
            assets=base.release.assets,
            key_id="",
        ),
        tag=base.tag,
        html_url=base.html_url,
        published_at=base.published_at,
        asset_urls=base.asset_urls,
    )
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="example/repo",
        release_fetcher=lambda *args, **kwargs: candidate,
    )
    status = service.check()
    assert status["state"] == "error"
    assert "最低版本" in status["error"]


def test_frozen_install_prepares_staged_exe(tmp_path):
    install_root = tmp_path / "app"
    install_root.mkdir()
    target = install_root / "dsv.exe"
    target.write_bytes(b"MZ old")
    payload = b"MZ new program"
    candidate = _release_candidate("frozen", payload)
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="frozen",
        version="0.1.0",
        target_path=target,
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: commands.append(command),
        restart_args=[str(target), "serve"],
    )
    service.check()
    service.download()
    _wait_download(service)
    service.install("0.2.0")
    command = commands[0]
    staged = Path(command[command.index("--staged") + 1])
    assert staged.read_bytes() == payload
    assert command[0].endswith(".exe")


class _BrokenResponse:
    def read(self, size: int = -1) -> bytes:
        raise RuntimeError("模拟读取中断")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _BrokenOpener:
    def open(self, request, timeout=None):
        return _BrokenResponse()


def test_download_worker_records_unexpected_read_error(tmp_path):
    """下载线程遇到底层读取异常时也必须落失败状态，不能一直停在下载中。"""
    payload = b"payload"
    candidate = _release_candidate("source", payload)
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=_BrokenOpener(),
        release_fetcher=lambda *args, **kwargs: candidate,
    )
    service.check()
    service.download()
    _wait_download(service)
    status = service.status()
    assert status["download"]["state"] == "failed"
    assert "模拟读取中断" in status["download"]["error"]


def test_safe_extract_rejects_windows_drive_member(tmp_path):
    """源码包里的盘符路径按越界处理，不落到暂存目录之外。"""
    archive = tmp_path / "bad.zip"
    archive.write_bytes(_source_zip({"C:/evil.txt": b"x"}))
    with pytest.raises(AppUpdateError) as excinfo:
        _safe_extract_zip(archive, tmp_path / "out")
    assert "越界路径" in str(excinfo.value)


def test_rollback_uses_backup_state(tmp_path):
    install_root = _make_source_install(tmp_path)
    backup = tmp_path / "install" / "LioVault.backup-old"
    backup.mkdir()
    (backup / "marker").write_text("old", encoding="utf-8")
    (tmp_path / "data" / "updates").mkdir(parents=True)
    (tmp_path / "data" / "updates" / "state.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "backup": {
                    "kind": "source",
                    "version": "0.0.9",
                    "path": str(backup),
                    "createdAt": "2026-11-13T00:00:00Z",
                },
            }
        ),
        encoding="utf-8",
    )
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="",
        spawn=lambda command, **kwargs: commands.append(command),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve"],
    )
    assert service.status()["backup"]["available"] is True
    service.rollback("rollback")
    command = commands[0]
    assert command[command.index("--mode") + 1] == "rollback"
    assert Path(command[command.index("--staged") + 1]) == backup


def test_rollback_without_backup_is_refused(tmp_path):
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "install",
        kind="source",
        version="0.1.0",
        repo="",
    )
    with pytest.raises(AppUpdateError) as excinfo:
        service.rollback("rollback")
    assert excinfo.value.status == 409


def _onedir_service(tmp_path, monkeypatch, layout):
    app_dir = tmp_path / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    exe = app_dir / "dsv.exe"
    exe.write_bytes(b"MZold")
    monkeypatch.setattr(app_version, "frozen_layout", lambda: layout)
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=app_dir,
        kind="frozen",
        version="0.7.22",
        target_path=exe,
        repo="",
        spawn=lambda command, **kwargs: None,
        shutdown=lambda: None,
        restart_args=[str(exe), "serve"],
    )
    return service, app_dir


def _onedir_zip_asset(payload):
    return UpdateAsset(
        name="liovault-0.7.23.zip",
        sha256=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
    )


def test_prepare_install_onedir_zip_stages_directory(tmp_path, monkeypatch):
    """文件夹安装收到 zip 程序包时解压成暂存目录并按目录名备份。"""
    service, _app_dir = _onedir_service(tmp_path, monkeypatch, "onedir")
    payload = _source_zip({"dsv.exe": b"MZnew", "_internal/base_library.zip": b"runtime"})
    download = tmp_path / "download.zip"
    download.write_bytes(payload)

    staged, backup = service._prepare_install(
        _release_candidate("frozen", payload), _onedir_zip_asset(payload), download
    )

    assert staged.is_dir()
    assert (staged / "dsv.exe").is_file()
    assert (staged / "_internal" / "base_library.zip").is_file()
    assert backup.parent == tmp_path
    assert backup.name.startswith("app.backup-")


def test_prepare_install_onedir_zip_refused_for_onefile_layout(tmp_path, monkeypatch):
    """单文件安装拒绝文件夹程序包,首次迁移必须手动安装。"""
    service, _app_dir = _onedir_service(tmp_path, monkeypatch, "onefile")
    payload = _source_zip({"dsv.exe": b"MZnew"})
    download = tmp_path / "download.zip"
    download.write_bytes(payload)

    with pytest.raises(AppUpdateError, match="手动安装文件夹版"):
        service._prepare_install(
            _release_candidate("frozen", payload), _onedir_zip_asset(payload), download
        )


def test_link_or_copy_accepts_copytree_string_paths(tmp_path):
    """copytree 的 copy_function 收到字符串路径;按 Path 假设会抛 AttributeError。"""
    source = tmp_path / "source"
    source.mkdir()
    (source / "runtime.dll").write_bytes(b"runtime")

    shutil.copytree(source, tmp_path / "helper", copy_function=_link_or_copy)

    assert (tmp_path / "helper" / "runtime.dll").read_bytes() == b"runtime"


def _onedir_release(payload, version="0.7.23"):
    asset = _onedir_zip_asset(payload)
    release = UpdateRelease(
        version=version,
        notes="",
        published_at="2026-12-16T00:00:00Z",
        destructive=False,
        min_version="",
        assets={"frozen": asset},
        key_id="",
    )
    return ReleaseCandidate(
        release=release,
        tag=f"v{version}",
        html_url="https://example.test/releases/tag/v0.7.23",
        published_at=release.published_at,
        asset_urls={"frozen": "https://example.test/package"},
    )


def test_install_unexpected_helper_error_resets_installing(tmp_path, monkeypatch):
    """helper 准备阶段抛未预期异常时必须复位状态并清掉暂存目录,不能永远停在安装中。"""
    service, _app_dir = _onedir_service(tmp_path, monkeypatch, "onedir")
    service.repo_name = "example/repo"
    payload = _source_zip({"dsv.exe": b"MZnew", "_internal/base_library.zip": b"runtime"})
    candidate = _onedir_release(payload)
    service.release_fetcher = lambda *args, **kwargs: candidate
    service.opener = _Opener(payload)
    service.check()
    service.download()
    _wait_download(service)

    def broken_helper():
        raise AttributeError("'str' object has no attribute 'parent'")

    monkeypatch.setattr(service, "_prepare_helper_exe", broken_helper)
    with pytest.raises(AppUpdateError) as excinfo:
        service.install("0.7.23")

    assert excinfo.value.status == 500
    assert "AttributeError" in str(excinfo.value)
    status = service.status()
    assert status["state"] != "installing"
    assert status["installStartedAt"] is None
    assert list(tmp_path.glob(".liovault-update-*")) == [], "失败的暂存目录要清掉"


def test_install_onefile_helper_error_removes_staged_exe(tmp_path, monkeypatch):
    """单文件版的暂存 exe 在 helper 准备失败时也要删除,不留垃圾。"""
    service, _app_dir = _onedir_service(tmp_path, monkeypatch, "onefile")
    service.repo_name = "example/repo"
    payload = b"MZnew" * 64
    candidate = _release_candidate("frozen", payload, version="0.7.23")
    service.release_fetcher = lambda *args, **kwargs: candidate
    service.opener = _Opener(payload)
    service.check()
    service.download()
    _wait_download(service)

    def broken_helper():
        raise AttributeError("boom")

    monkeypatch.setattr(service, "_prepare_helper_exe", broken_helper)
    with pytest.raises(AppUpdateError):
        service.install("0.7.23")

    assert list(tmp_path.glob(".liovault-update-*")) == []


def test_same_version_download_reports_current_and_can_reinstall(tmp_path):
    """同版本的包还在下载目录时显示已是最新,但允许重新安装修复。"""
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(dict.fromkeys(_REQUIRED_SOURCE_FILES, b"x"))
    candidate = _release_candidate("source", payload, version="0.1.0")
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: commands.append(command),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve"],
    )
    service.check()
    service.download()
    _wait_download(service)
    status = service.check()
    assert status["download"]["state"] == "downloaded"
    assert status["state"] == "current", "同版本不能显示成已下载待安装"

    service.install("0.1.0")
    assert len(commands) == 1, "同版本允许重新安装"


def test_install_lower_version_is_still_refused(tmp_path):
    """低于当前版本的包仍然拒绝安装。"""
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(dict.fromkeys(_REQUIRED_SOURCE_FILES, b"x"))
    candidate = _release_candidate("source", payload, version="0.1.0")
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.2.0",
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda *args, **kwargs: None,
    )
    service.check()
    service.download()
    _wait_download(service)
    with pytest.raises(AppUpdateError) as excinfo:
        service.install("0.1.0")
    assert excinfo.value.status == 409


def test_install_exposes_install_started_at(tmp_path):
    """安装中状态带开始时间,页面刷新后仍能判断等待是否超时。"""
    install_root = _make_source_install(tmp_path)
    payload = _source_zip(dict.fromkeys(_REQUIRED_SOURCE_FILES, b"new"))
    candidate = _release_candidate("source", payload)
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: None,
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve"],
    )
    service.check()
    service.download()
    _wait_download(service)

    status = service.install("0.2.0")

    assert status["state"] == "installing"
    assert status["installStartedAt"]


def test_helper_root_leaves_install_directory_in_portable_mode(tmp_path, monkeypatch):
    """便携模式数据根在安装目录内时，助手改放系统临时目录，不能留在待替换目录里。"""
    app_dir = tmp_path / "liovault"
    app_dir.mkdir()
    (app_dir / "portable.txt").write_text("", encoding="utf-8")
    external_temp = tmp_path / "system-temp"
    external_temp.mkdir()
    monkeypatch.setattr("host.app_update.tempfile.gettempdir", lambda: str(external_temp))
    monkeypatch.setattr(app_version, "frozen_layout", lambda: "onefile")
    service = AppUpdateService(
        data_root=app_dir,
        install_root=app_dir,
        kind="frozen",
        version="0.7.26",
        target_path=app_dir / "dsv.exe",
        repo="",
    )

    root = service._helper_root()
    assert root.parent.resolve() == external_temp.resolve()
    assert not root.resolve().is_relative_to(app_dir.resolve())
    helper = service._prepare_helper_exe()
    assert helper.is_file()
    assert not helper.resolve().is_relative_to(app_dir.resolve())


def test_helper_root_keeps_data_directory_helpers_when_outside_install(tmp_path):
    """常规安装的数据目录在安装目录之外时，助手位置保持 data/updates/helpers。"""
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=tmp_path / "app",
        kind="frozen",
        version="0.7.26",
        target_path=tmp_path / "app" / "dsv.exe",
        repo="",
    )
    assert service._helper_root() == service.helpers_root


def test_outside_install_cwd_skips_portable_data_root_inside_install(tmp_path, monkeypatch):
    """便携模式的数据根就是安装目录时，助手工作目录改选安装目录外的目录。"""
    app_dir = tmp_path / "liovault"
    app_dir.mkdir()
    external_temp = tmp_path / "system-temp"
    external_temp.mkdir()
    monkeypatch.setattr("host.app_update.tempfile.gettempdir", lambda: str(external_temp))
    service = AppUpdateService(
        data_root=app_dir,
        install_root=app_dir,
        kind="frozen",
        version="0.7.26",
        target_path=app_dir / "dsv.exe",
        repo="",
    )
    monkeypatch.chdir(app_dir)

    cwd = service._outside_install_cwd()

    assert cwd.resolve() == external_temp.resolve()
    assert not cwd.resolve().is_relative_to(app_dir.resolve())


def test_portable_onedir_install_uses_external_helper_and_cwd(tmp_path, monkeypatch):
    """便携文件夹版安装交给安装目录外的助手与工作目录，目标仍是程序目录备份。"""
    app_dir = tmp_path / "liovault"
    app_dir.mkdir()
    exe = app_dir / "dsv.exe"
    exe.write_bytes(b"MZold")
    (app_dir / "portable.txt").write_text("", encoding="utf-8")
    external_temp = tmp_path / "system-temp"
    external_temp.mkdir()
    monkeypatch.setattr("host.app_update.tempfile.gettempdir", lambda: str(external_temp))
    monkeypatch.setattr(app_version, "frozen_layout", lambda: "onedir")
    payload = _source_zip({"dsv.exe": b"MZnew", "_internal/base_library.zip": b"runtime"})
    candidate = _onedir_release(payload)
    commands = []
    service = AppUpdateService(
        data_root=app_dir,
        install_root=app_dir,
        kind="frozen",
        version="0.7.22",
        target_path=exe,
        repo="example/repo",
        opener=_Opener(payload),
        release_fetcher=lambda *args, **kwargs: candidate,
        spawn=lambda command, **kwargs: commands.append((command, kwargs)),
        shutdown=lambda: None,
        restart_args=[str(exe), "serve"],
    )
    service.check()
    service.download()
    _wait_download(service)
    monkeypatch.chdir(app_dir)

    status = service.install("0.7.23")

    assert status["state"] == "installing"
    command, kwargs = commands[0]
    helper_path = Path(command[0])
    assert not helper_path.resolve().is_relative_to(app_dir.resolve())
    assert not Path(kwargs["cwd"]).resolve().is_relative_to(app_dir.resolve())
    staged = Path(command[command.index("--staged") + 1])
    backup = Path(command[command.index("--backup") + 1])
    assert staged.parent == tmp_path
    assert backup.parent == tmp_path
    assert backup.name.startswith("liovault.backup-0.7.22-")
