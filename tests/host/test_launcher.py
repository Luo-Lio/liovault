"""单进程入口的启动联动、任务 API 端到端与资源回收回归测试。

向导子进程、首行握手与 URL 令牌已退役:launch 只启动**一个进程**,任务队列
内嵌其中,经同源 ``/api`` 暴露;这里的用例全程离线(离线 opener + 真缓存)。
"""

import json
import urllib.error

import pytest

from core.library.manifest import read_manifest
from host.launcher import launch
from tests.conftest import KNOWN_BUNDLE, KNOWN_GROUP
from tests.helpers import get, make_games_root, post, raw, status, wait_until


class OfflineOpener:
    """没有网络实现的 opener,缓存缺失时只能明确失败。"""

    def open(self, request, timeout=None):
        """拒绝给定 request;timeout 不改变行为,恒抛 URLError。"""
        raise urllib.error.URLError("offline")


def test_launch_serves_config_without_wizard(tmp_library, repo_root, launch_deps):
    """单进程:配置不再有向导端点;任务 API 就在本进程的 ``/api`` 上。

    主程序不再内置游戏,``/api/games`` 来自已安装插件;全新注册目录下为空。
    """
    launcher = launch(tmp_library, repo_root / "viewer", repo_root / "games",
                      open_browser=False, **launch_deps)
    try:
        cfg = json.loads(get(launcher.readonly_port, "/config.json").body)
        assert cfg == {"schema": 1, "libraryRoot": "/lib"}
        assert json.loads(get(launcher.readonly_port, "/api/games").body) == {
            "games": []
        }
    finally:
        launcher.stop()


def test_launcher_configures_plugin_repository_when_no_plugins_are_installed(tmp_path, repo_root, monkeypatch):
    from host import launcher as launcher_module

    monkeypatch.setattr(launcher_module, "writable_root", lambda: tmp_path / "writable")
    games_root = tmp_path / "empty-games"
    games_root.mkdir()
    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        games_root,
    )
    try:
        assert launcher._plugins.plugins() == []
        assert launcher._plugin_repository is not None
        assert launcher._plugin_repository.index_url == launcher_module.PLUGIN_INDEX_URL
    finally:
        launcher.stop()


def test_update_proxy_follows_settings(tmp_path, repo_root, monkeypatch):
    """手动地址优先;关闭时直连;自动模式每次重读系统代理。"""
    from host import launcher as launcher_module
    from host.settings import Settings

    monkeypatch.setattr(launcher_module, "writable_root", lambda: tmp_path / "writable")
    games_root = tmp_path / "empty-games"
    games_root.mkdir()
    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        games_root,
        settings=Settings(proxy_mode="manual", proxy_url="http://127.0.0.1:7890"),
    )
    try:
        assert launcher._update_proxy() == "http://127.0.0.1:7890"

        launcher._settings["current"] = Settings(proxy_mode="off")
        assert launcher._update_proxy() == ""

        launcher._settings["current"] = Settings(proxy_mode="auto")
        monkeypatch.setattr(launcher_module, "system_proxy", lambda: "http://127.0.0.1:1080")
        assert launcher._update_proxy() == "http://127.0.0.1:1080"
    finally:
        launcher.stop()


def test_translation_source_uses_update_proxy_opener(tmp_path, repo_root, monkeypatch):
    """翻译源取回与程序、插件更新共用同一个代理 opener,而非采集直连 opener。"""
    from core.netproxy import ProxyOpener
    from host import launcher as launcher_module
    from host.settings import Settings

    monkeypatch.setattr(launcher_module, "writable_root", lambda: tmp_path / "writable")
    games_root = tmp_path / "empty-games"
    games_root.mkdir()
    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        games_root,
        settings=Settings(proxy_mode="manual", proxy_url="http://127.0.0.1:7890"),
    )
    try:
        opener = launcher._host.translation_source._opener
        assert isinstance(opener, ProxyOpener)
        assert opener is launcher._update_opener
        assert opener is launcher._host.app_update.opener
        assert launcher._opener is None
        assert launcher._update_proxy() == "http://127.0.0.1:7890"
        launcher._settings["current"] = Settings(proxy_mode="off")
        assert launcher._update_proxy() == ""
        launcher._settings["current"] = Settings(proxy_mode="auto")
        monkeypatch.setattr(launcher_module, "system_proxy", lambda: "http://127.0.0.1:1080")
        assert launcher._update_proxy() == "http://127.0.0.1:1080"
    finally:
        launcher.stop()


def test_launcher_storage_migration_persists_settings_without_switching_root(
    tmp_path, repo_root, monkeypatch
):
    """Launcher 接线保存新 storageRoot,但运行中的库和存储根不活切换。"""
    from host import launcher as launcher_module
    from host.settings import Settings

    source = tmp_path / "storage"
    library = source / "library-root"
    library.mkdir(parents=True)
    (library / "library.json").write_text(
        '{"schema":1,"library_id":"0123456789abcdef0123456789abcdef"}',
        encoding="utf-8",
    )
    (source / "data").mkdir()
    (source / "data" / "cache.bin").write_bytes(b"cache")
    monkeypatch.setattr(launcher_module, "writable_root", lambda: source)
    saved = []
    monkeypatch.setattr(launcher_module, "save_settings", saved.append)

    launcher = launcher_module.Launcher(
        library,
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(storage_root=str(source), library_root=str(library)),
    )
    try:
        target = tmp_path / "new-storage"
        snapshot = launcher._location.start_storage_migrate(str(target))
        assert snapshot["kind"] == "storage-migrate"
        wait_until(lambda: launcher._location.job()["state"] == "done")
        assert saved[-1].storage_root == str(target)
        assert saved[-1].library_root == str(target / "library-root")
        assert launcher._settings["current"] == saved[-1]
        assert launcher._host.library_root == library
        assert launcher._location.location()["storageRoot"] == str(source)
    finally:
        launcher.stop()


def test_library_paths_stay_read_only(tmp_library, repo_root, launch_deps):
    """库路径依旧 405;跨站信号的 ``/api`` 写请求被 403 拒绝,不产生任务。"""
    launcher = launch(tmp_library, repo_root / "viewer", repo_root / "games",
                      open_browser=False, **launch_deps)
    try:
        port = launcher.readonly_port
        (tmp_library / "manifest.json").write_text('{"schema":1,"games":[]}', encoding="utf-8")
        assert raw(port, "POST", "/lib/manifest.json", b"{}", {}).status == 405
        assert raw(port, "POST", "/api/tasks", b'{"game":"tskx"}',
                   {"Origin": "http://evil.example"}).status == 403
        assert raw(port, "POST", "/api/import", b"{}", {}).status == 404
    finally:
        launcher.stop()


def test_stop_releases_port_and_is_idempotent(tmp_library, repo_root, launch_deps):
    """stop 释放端口(后续连接失败),重复调用安全。"""
    launcher = launch(tmp_library, repo_root / "viewer", repo_root / "games",
                      open_browser=False, **launch_deps)
    launcher.stop()
    with pytest.raises(OSError):
        get(launcher.readonly_port, "/config.json")
    launcher.stop()


@pytest.mark.parametrize("open_browser", [False, True])
def test_browser_opens_only_after_service_is_ready(tmp_library, repo_root, launch_deps, monkeypatch, open_browser):
    """浏览器开关生效;允许打开时服务已经可用(任务 API 可读)。"""
    opened = []

    def open_url(url):
        """记录浏览器导航,现场通过 HTTP 核对服务已就绪,返回成功。"""
        from urllib.parse import urlsplit

        assert json.loads(get(urlsplit(url).port, "/api/games").body)["games"] == []
        opened.append(url)
        return True

    monkeypatch.setattr("host.launcher.webbrowser.open", open_url)
    launcher = launch(tmp_library, repo_root / "viewer", repo_root / "games",
                      open_browser=open_browser, **launch_deps)
    try:
        assert launcher.url == f"http://127.0.0.1:{launcher.readonly_port}/"
        assert opened == ([launcher.url] if open_browser else [])
    finally:
        launcher.stop()


def test_end_to_end_launch_collect_pipeline(tmp_library, repo_root, launch_deps, tmp_path, monkeypatch):
    """端到端:launch → 同源 ``/api`` → 真采集(离线 opener + 真缓存),单进程完成。

    主程序不再内置游戏。注册目录只提供 ``game.json`` 元数据,采集所需的游戏
    模块由最小假模块注入;本用例验证的是启动、任务 API、采集与发布链路本身。
    """
    if not (launch_deps["cache_dir"] / KNOWN_BUNDLE).is_file():
        pytest.skip("本机缓存缺少 bundle:" + KNOWN_BUNDLE)
    from types import SimpleNamespace

    fake_module = SimpleNamespace(classify=lambda key: None)
    monkeypatch.setattr(
        "collector.wizard._collect_module", lambda *args, **kwargs: fake_module
    )
    monkeypatch.setattr(
        "collector.pipeline.run._resolve_module",
        lambda game_id, injected: injected if injected is not None else fake_module,
    )
    # make_runner 沿用默认报告路径;只在本用例把报告隔离到临时目录。
    monkeypatch.setattr(
        "collector.pipeline.run.default_report_path", lambda *args, **kwargs: tmp_path / "report.json"
    )
    launcher = launch(tmp_library, repo_root / "viewer", make_games_root(tmp_path),
                      open_browser=False, opener=OfflineOpener(),
                      cdn="https://example.invalid/", **launch_deps)
    try:
        port = launcher.readonly_port
        response = post(port, "/api/tasks", {"game": "tskx", "groups": [KNOWN_GROUP], "limit": 1})
        assert response.status == 202
        tid = json.loads(response.body)["id"]
        wait_until(lambda: status(port, tid)["state"] in {"done", "failed", "cancelled"})
        result = status(port, tid)
        assert result["state"] == "done", result.get("error")
        assert read_manifest(tmp_library).games[0].generation
        assert json.loads(post(port, "/api/verify", {"game": "tskx"}).body)["ok"] is True
        registry = json.loads(get(port, "/registry.json").body)
        assert registry["installed"]["tskx"]["generation"]
        assert status(port, tid)["generation"] is None
    finally:
        launcher.stop()


def test_library_migration_switches_same_port_and_serves_new_root(
    tmp_library_with_g0001, tmp_path, repo_root, launch_deps, monkeypatch
):
    """迁移完成后同一端口继续服务新库;设置落盘,回调与历史跨 host 保留。"""
    import shutil
    from pathlib import Path

    from host import launcher as launcher_module

    saved = []

    def record_save(settings):
        """记录写入的设置,不碰真实用户目录。"""
        saved.append(settings)
        return tmp_path / "settings.json"

    monkeypatch.setattr(launcher_module, "save_settings", record_save)
    launcher = launch(
        tmp_library_with_g0001,
        repo_root / "viewer",
        make_games_root(tmp_path),
        open_browser=False,
        opener=OfflineOpener(),
        **launch_deps,
    )
    try:
        port = launcher.readonly_port
        def callback():
            return None
        launcher.activate_fn = callback
        before = json.loads(get(port, "/stats.json").body)
        tskx = next(game for game in before["games"] if game["id"] == "tskx")
        assert tskx["installed"] is True
        before_apps = json.loads(get(port, "/api/apps").body)
        assert Path(before_apps["libraryRoot"]) == tmp_library_with_g0001.resolve()

        target = tmp_path / "migrated-library"
        response = post(port, "/api/library/migrate", {"target": str(target)})
        assert response.status == 202

        def job_state() -> str:
            """轮询任务状态;切换瞬间连接可能被拒,按未完成处理。"""
            try:
                return json.loads(get(port, "/api/library/job").body)["state"]
            except OSError:
                return "switching"

        wait_until(lambda: job_state() == "done")
        assert launcher.readonly_port == port
        assert launcher.url == f"http://127.0.0.1:{port}/"
        assert launcher._host.library_root == target
        assert launcher._host.activate_fn is callback
        assert launcher._host.task_history is launcher._history
        assert saved[-1].library_root == str(target)
        apps = json.loads(get(port, "/api/apps").body)
        assert Path(apps["libraryRoot"]) == target.resolve()

        # 删掉旧库后仍能从同一端口读到新库,证明服务的根已经切过去。
        shutil.rmtree(tmp_library_with_g0001)
        after = json.loads(get(port, "/stats.json").body)
        after_tskx = next(game for game in after["games"] if game["id"] == "tskx")
        assert after_tskx["installed"] is True
        assert after_tskx["generation"] == tskx["generation"]
        assert get(port, "/api/games").status == 200
    finally:
        launcher.stop()


def test_apply_settings_updates_task_retention_without_restart(tmp_path, repo_root):
    """设置页改保留天数后运行中的 TaskManager 立即改期,不重建 host。"""
    import dataclasses

    from host import launcher as launcher_module
    from host.settings import Settings

    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(port=0, task_retention_days=30),
    )
    try:
        manager = launcher._host.tasks
        assert manager.retention_seconds == 30 * 24 * 3600
        updated = dataclasses.replace(
            launcher._settings["current"], task_retention_days=3
        )
        launcher._apply_settings(updated)
        assert launcher._host.tasks is manager
        assert manager.retention_seconds == 3 * 24 * 3600
    finally:
        launcher.stop()


def test_apply_settings_prunes_history_immediately(tmp_path, repo_root, monkeypatch):
    """改保留天数时,内存历史与 tasks.jsonl 一起按新保留期裁剪。"""
    import dataclasses
    from datetime import datetime, timedelta, timezone

    from host import launcher as launcher_module
    from host.settings import Settings
    from host.task_journal import TaskJournal

    monkeypatch.setattr(
        launcher_module, "save_settings", lambda settings: tmp_path / "settings.json"
    )
    journal = TaskJournal(tmp_path / "tasks.jsonl")
    launcher = launcher_module.Launcher(
        tmp_path / "library",
        repo_root / "viewer",
        repo_root / "games",
        settings=Settings(port=0, task_retention_days=30),
        journal=journal,
    )
    try:
        now = datetime.now(timezone.utc)
        old = (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        launcher._history[:] = [
            {
                "id": f"task-{index}",
                "game": "tskx",
                "state": "done",
                "started_at": old if index == 0 else recent,
                "ended_at": old if index == 0 else recent,
            }
            for index in range(9)
        ]
        updated = dataclasses.replace(
            launcher._settings["current"], task_retention_days=3
        )
        launcher._apply_settings(updated)

        # 超过 3 天的 1 条被裁掉，保留期内的 8 条留下。
        assert [doc["id"] for doc in launcher._history] == [
            f"task-{index}" for index in range(1, 9)
        ]
        lines = (tmp_path / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 8
    finally:
        launcher.stop()
