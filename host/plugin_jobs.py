"""远程插件安装任务的进程内状态与后台执行。"""

from __future__ import annotations

import re
import threading
import uuid
from collections import deque
from datetime import datetime, timezone

from host.plugin_repository import PluginRepositoryError

_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_WINDOWS_PATH = re.compile(r"(?i)(?<![\w])(?:[a-z]:[\\/]|\\\\)[^\s,;)]*")
_POSIX_PATH = re.compile(r"(?<![\w:])/(?:[^/\s,;]+/)*[^/\s,;)]*")
_MAX_TERMINAL_JOBS = 20


class PluginInstallJobsError(RuntimeError):
    """在线插件安装任务无法创建。"""


class PluginInstallJobConflict(PluginInstallJobsError):
    """同一插件已有安装任务运行。"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_error(error: Exception) -> str:
    message = str(error).strip() or "在线插件安装失败。"
    message = _WINDOWS_PATH.sub("[本机路径]", message)
    return _POSIX_PATH.sub("[本机路径]", message)


class PluginInstallJobs:
    """保留运行任务与最近 20 条终态记录，允许不同插件并行安装。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._publish_lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._terminal_ids: deque[str] = deque()

    def start(self, host, plugin_id: str, version: str) -> dict:
        """创建 daemon 安装线程，并立即返回任务快照。"""
        if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
            raise PluginInstallJobsError("插件 id 格式无效。")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise PluginInstallJobsError("插件版本必须是三段数字版本。")
        manager = host.plugins
        repository = host.plugin_repository
        if manager is None:
            raise PluginInstallJobsError("本实例未装配插件管理器")
        if manager.installed_root is None:
            raise PluginInstallJobsError("本实例未配置插件安装目录")
        if repository is None:
            raise PluginInstallJobsError("本实例未装配在线插件仓库")

        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "pluginId": plugin_id,
            "version": version,
            "state": "running",
            "phase": "checking",
            "bytesDone": 0,
            "bytesTotal": None,
            "error": None,
            "startedAt": _utc_now(),
            "endedAt": None,
        }
        with self._lock:
            if any(
                item["pluginId"] == plugin_id and item["state"] == "running"
                for item in self._jobs.values()
            ):
                raise PluginInstallJobConflict(f"插件 {plugin_id} 已有安装任务正在运行。")
            self._jobs[job_id] = job
            accepted = job.copy()

        thread = threading.Thread(
            target=self._run,
            args=(host, manager, repository, job_id),
            name=f"plugin-install-{plugin_id}",
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError as exc:
            self._finish(job_id, "failed", _safe_error(exc))
        return accepted

    def list(self) -> list[dict]:
        """返回按创建时间倒序的任务快照。"""
        with self._lock:
            return [job.copy() for job in reversed(self._jobs.values())]

    def _run(self, host, manager, repository, job_id: str) -> None:
        with self._lock:
            job = self._jobs[job_id]
            plugin_id = job["pluginId"]
            version = job["version"]

        def progress(done: int, total: int | None) -> None:
            with self._lock:
                current = self._jobs.get(job_id)
                if current is not None and current["state"] == "running":
                    current["bytesDone"] = max(0, int(done))
                    current["bytesTotal"] = (
                        max(0, int(total)) if total is not None else None
                    )

        def phase(value: str) -> None:
            with self._lock:
                current = self._jobs.get(job_id)
                if current is not None and current["state"] == "running":
                    current["phase"] = value

        try:
            result = repository.install(
                manager,
                plugin_id,
                version,
                progress=progress,
                phase=phase,
            )
            if result.get("id") != plugin_id or result.get("version") != version:
                raise PluginRepositoryError("在线插件安装器返回的 id 或版本不一致。")
            phase("publishing")
            with self._publish_lock:
                manager.refresh()
                host.refresh_plugin_games()
                host.publish_plugin_seed(plugin_id)
        except Exception as exc:
            self._finish(job_id, "failed", _safe_error(exc))
            return
        self._finish(job_id, "done", None)

    def _finish(self, job_id: str, state: str, error: str | None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["state"] = state
            job["phase"] = state
            job["error"] = error
            job["endedAt"] = _utc_now()
            self._terminal_ids.append(job_id)
            if len(self._terminal_ids) > _MAX_TERMINAL_JOBS:
                del self._jobs[self._terminal_ids.popleft()]


__all__ = [
    "PluginInstallJobConflict",
    "PluginInstallJobs",
    "PluginInstallJobsError",
]
