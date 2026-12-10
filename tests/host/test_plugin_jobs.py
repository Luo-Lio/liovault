"""在线插件安装任务的并发与终态保留。"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from host.plugin_jobs import PluginInstallJobs
from tests.helpers import wait_until


def test_jobs_retain_only_the_most_recent_twenty_terminal_tasks(tmp_path):
    plugin_ids = [f"demo-{index:02d}" for index in range(25)]
    entered = {plugin_id: threading.Event() for plugin_id in plugin_ids}
    release = {plugin_id: threading.Event() for plugin_id in plugin_ids}

    class Manager:
        installed_root = tmp_path / "plugins"

        def refresh(self):
            return None

    class Repository:
        def install(self, _manager, plugin_id, version, *, progress, phase):
            entered[plugin_id].set()
            if not release[plugin_id].wait(timeout=10):
                raise AssertionError("测试未及时释放后台安装任务")
            return {"id": plugin_id, "version": version}

    manager = Manager()
    host = SimpleNamespace(
        plugins=manager,
        plugin_repository=Repository(),
        refresh_plugin_games=lambda: None,
        publish_plugin_seed=lambda _plugin_id: None,
    )
    jobs = PluginInstallJobs()
    started = {
        plugin_id: jobs.start(host, plugin_id, "1.0.0")
        for plugin_id in plugin_ids
    }

    try:
        assert all(event.wait(timeout=5) for event in entered.values())
        for plugin_id in plugin_ids:
            release[plugin_id].set()
            wait_until(lambda job_id=started[plugin_id]["id"]: next(
                item for item in jobs.list()
                if item["id"] == job_id
            )["state"] == "done")
    finally:
        for event in release.values():
            event.set()

    retained = jobs.list()
    assert len(retained) == 20
    assert {item["pluginId"] for item in retained} == set(plugin_ids[5:])
    assert all(item["state"] == "done" for item in retained)
