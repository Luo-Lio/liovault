"""程序更新中心:检查 GitHub 发布、下载程序包、移交外部 helper 安装与回滚。

程序更新分三件事,本模块只做前两件与第三件的准备工作:

1. **检查**:按构建常量 :data:`core.identity.REPOSITORY` 读 GitHub 最新
   Release,验签并解析 ``liovault-update.json``;
2. **下载**:把当前发行形态对应的程序包下载到用户数据目录,按清单校验大小与
   SHA-256;
3. **安装/回滚**:把程序包复制或解压到安装目录同卷的暂存位置,再启动
   :mod:`host.update_helper`。helper 等当前进程退出后替换目录或 exe,保留
   上一版并重启。

服务层只暴露状态文档与动作,不直接执行替换,因为 Windows 无法替换正在运行的
exe,源码目录也可能被当前进程占用。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import zipfile
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from core import identity
from core import version as app_version
from core.fsutil import atomic_write_json
from core.paths import writable_root
from core.timeutil import utc_now as _utc_now
from core.update.github import fetch_latest_release
from core.update.release import ReleaseCandidate, ReleaseError, UpdateAsset

#: 下载分块大小(256 KiB):进度足够细,又不会把大包切得太碎。
DOWNLOAD_CHUNK = 256 * 1024

#: 下载线程与状态轮询的默认超时。
DOWNLOAD_TIMEOUT = 60.0

#: 检查结果缓存秒数;打开更新中心不会每次都打 GitHub。
CHECK_TTL_SECONDS = 600

#: 源码包必须包含的文件(相对源码根),用来拒绝结构不对的 zip。
_REQUIRED_SOURCE_FILES = (
    "collector/cli.py",
    "core/version.py",
    "viewer/index.html",
    "games/index.json",
)

#: 暂存目录/备份名的安全字符检查。
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class AppUpdateError(RuntimeError):
    """程序更新动作被拒绝,并携带建议的 HTTP 状态码。"""

    def __init__(self, status: int, message: str) -> None:
        """保存状态码与可读原因。

        Args:
            status: HTTP 状态码。
            message: 给界面看的中文原因。

        复杂度:
            时间/空间 O(1)。
        """
        super().__init__(message)
        self.status = int(status)


def _read_json(path: Path) -> dict[str, Any] | None:
    """读取 JSON 对象;文件缺失或损坏时返回 ``None``(状态展示不因坏文件崩溃)。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return doc if isinstance(doc, dict) else None


def _write_json_atomic(path: Path, doc: Mapping[str, Any]) -> None:
    """原子写入 JSON 文档。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, dict(doc))


def _safe_asset_name(name: str) -> str:
    """确认资产名是单一文件名,可安全拼进下载目录。"""
    if not name or name in (".", "..") or not _SAFE_NAME_RE.fullmatch(name):
        raise AppUpdateError(400, f"程序包文件名不合法: {name!r}")
    return name


def _sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256。"""
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_within_path(path: Path, root: Path) -> bool:
    """判断路径是否位于给定目录内（含目录本身）。

    Args:
        path: 待检查路径。
        root: 目录边界。

    Returns:
        bool: 路径与边界相同或位于其下时返回 ``True``；无法规范化时返回 ``False``。

    复杂度:
        时间 O(路径长度)，空间 O(1)。
    """
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _describe_error(exc: BaseException) -> str:
    """生成给界面看的异常说明。

    已知的错误类型本身就是可读中文,直接用原文;未预期的异常带上类型名,
    否则只剩一句 ``'str' object has no attribute 'parent'`` 无从判断。
    """
    if isinstance(exc, (AppUpdateError, OSError, ValueError, TypeError)):
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


def _remove_tree(path: Path) -> None:
    """删除暂存目录;失败不阻断主流程,由下一次安装覆盖。"""
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _copy_file(source: Path, destination: Path) -> None:
    """复制文件并尽量保留元数据。"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _link_or_copy(source: Path, destination: Path) -> None:
    """优先硬链接、失败退回复制(供 copytree 的 copy_function)。

    ``shutil.copytree`` 调用 copy_function 时传的是 ``os.path.join`` 得到的
    字符串,不是 Path;这里先归一化,否则取 ``destination.parent`` 会抛
    ``AttributeError``。
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        shutil.copy2(source, destination)


def _spawn_detached(command: list[str], *, cwd: Path, env: Mapping[str, str] | None = None) -> None:
    """以脱离当前会话的方式启动 helper。"""
    options: dict[str, Any] = {
        "close_fds": True,
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": dict(env) if env is not None else None,
    }
    if options["env"] is None:
        options.pop("env")
    if os.name == "nt":
        options["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
    else:
        options["start_new_session"] = True
    subprocess.Popen(list(command), **options)


def _safe_extract_zip(archive: Path, destination: Path) -> None:
    """解压源码包,拒绝绝对路径、``..`` 与符号链接。"""
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            name = info.filename.replace("\\", "/")
            pure = PurePosixPath(name)
            if (
                not name
                or pure.is_absolute()
                or any(part == ".." for part in pure.parts)
                or ":" in name
            ):
                # 冒号在 Windows 上无效,``C:/...`` 这类成员还可能被拼成盘符路径。
                raise AppUpdateError(400, f"源码包含越界路径: {info.filename}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise AppUpdateError(400, f"源码包含符号链接: {info.filename}")
            target = destination.joinpath(*pure.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, open(target, "wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)


def _find_source_root(extracted: Path) -> Path:
    """在解压结果中找到含必需文件的源码根。"""
    candidates = [extracted]
    candidates.extend(
        child for child in sorted(extracted.iterdir()) if child.is_dir()
    )
    for candidate in candidates:
        if all((candidate / relative).is_file() for relative in _REQUIRED_SOURCE_FILES):
            return candidate
    raise AppUpdateError(400, "源码包结构不对,缺少 collector/cli.py 等必需文件")


def _root_exes(root: Path) -> list[Path]:
    """列出根目录下的 exe 文件(按名排序)。"""
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() == ".exe")


def _find_onedir_root(extracted: Path) -> Path:
    """在解压结果中找到根目录含 exe 的 onedir 程序根。"""
    candidates = [extracted]
    candidates.extend(
        child for child in sorted(extracted.iterdir()) if child.is_dir()
    )
    for candidate in candidates:
        if _root_exes(candidate):
            return candidate
    raise AppUpdateError(400, "程序包结构不对,根目录缺少 exe")


def _promote_extracted_root(staged: Path, root: Path) -> Path:
    """把真正的程序根提到暂存根,helper 只认一个目录。"""
    if root == staged:
        return staged
    promoted = staged.with_name(staged.name + "-root")
    try:
        os.replace(root, promoted)
        _remove_tree(staged)
        os.replace(promoted, staged)
    except OSError as exc:
        _remove_tree(staged)
        _remove_tree(promoted)
        raise AppUpdateError(500, f"整理程序包失败：{exc}") from None
    return staged


class AppUpdateService:
    """程序更新状态与动作。线程安全以锁保护共享快照。"""

    def __init__(
        self,
        *,
        data_root: str | Path | None = None,
        install_root: str | Path | None = None,
        kind: str | None = None,
        version: str | None = None,
        target_path: str | Path | None = None,
        repo: str | None = None,
        opener: Any | None = None,
        public_key: bytes | None = None,
        release_fetcher: Callable[..., ReleaseCandidate] | None = None,
        spawn: Callable[..., None] | None = None,
        shutdown: Callable[[], None] | None = None,
        restart_args: list[str] | None = None,
        check_ttl: float = CHECK_TTL_SECONDS,
        download_timeout: float = DOWNLOAD_TIMEOUT,
    ) -> None:
        """装配程序更新服务。

        Args:
            data_root: 可写数据根;缺省为 :func:`collector.paths.writable_root`。
            install_root: 程序安装根;缺省由 :mod:`core.version` 判定。
            kind: ``source`` / ``frozen``;缺省按当前运行形态。
            version: 当前程序版本;缺省 :data:`core.version.APP_VERSION`。
            target_path: 冻结态 exe 路径;缺省当前 exe。
            repo: 更新源 ``owner/repo``;缺省 :data:`core.identity.REPOSITORY`。
            opener: 可注入的 urllib opener。
            public_key: 可注入的更新签名公钥。
            release_fetcher: 可注入的 Release 读取函数(测试离线用)。
            spawn: 可注入的 helper 启动函数。
            shutdown: 安装/回滚前让当前进程退出的回调。
            restart_args: 更新后重启命令;缺省 :func:`core.version.restart_command`。
            check_ttl: 检查结果缓存秒数。
            download_timeout: 单次下载请求超时秒数。
        """
        self.data_root = Path(data_root) if data_root is not None else writable_root()
        self.kind = kind or app_version.distribution_kind()
        if self.kind not in ("source", "frozen"):
            raise ValueError(f"未知发行形态: {self.kind!r}")
        self.install_root = (
            Path(install_root) if install_root is not None else app_version.install_root()
        ).resolve()
        self.version = str(version or app_version.APP_VERSION)
        self.target_path = (
            Path(target_path).resolve()
            if target_path is not None
            else (app_version.executable_path() if self.kind == "frozen" else None)
        )
        self.repo_name = identity.REPOSITORY if repo is None else str(repo).strip()
        self.public_key = public_key
        self.release_fetcher = release_fetcher or fetch_latest_release
        self.spawn = spawn or _spawn_detached
        self.shutdown = shutdown
        if opener is None:
            from collector.fetch import no_proxy_opener

            opener = no_proxy_opener()
        self.opener = opener
        self.restart_args = list(restart_args) if restart_args is not None else app_version.restart_command()
        self.check_ttl = max(0.0, float(check_ttl))
        self.download_timeout = max(1.0, float(download_timeout))

        self.updates_root = self.data_root / "updates"
        self.download_root = self.updates_root / "download"
        self.helpers_root = self.updates_root / "helpers"
        self.state_path = self.updates_root / "state.json"
        self.result_path = self.updates_root / "result.json"

        self._lock = threading.Lock()
        self._release: ReleaseCandidate | None = None
        self._checked_at: str | None = None
        self._checked_monotonic = 0.0
        self._release_repo = ""
        self._checked_repo = ""
        self._check_error: str | None = None
        self._download_state = "none"
        self._download_done = 0
        self._download_total = 0
        self._download_error: str | None = None
        self._download_path: Path | None = None
        self._download_thread: threading.Thread | None = None
        self._check_thread: threading.Thread | None = None
        self._installing = False
        self._install_error: str | None = None
        self._install_started_at: str | None = None

    # --- 状态 -----------------------------------------------------------------

    def repo(self) -> str:
        """返回构建时固定的更新源;空串表示这个构建不检查程序更新。"""
        return self.repo_name

    def status(self) -> dict[str, Any]:
        """返回界面可直接渲染的状态文档。"""
        repo = self.repo()
        with self._lock:
            # 检查结果与下载状态只属于产生它们的那一个更新源；切换仓库后
            # 旧结果不能在界面上冒充新源的版本。
            same_release_repo = self._release_repo == repo
            same_check_repo = self._checked_repo == repo
            release = self._release if same_release_repo else None
            checked_at = self._checked_at if same_check_repo else None
            check_error = self._check_error if same_check_repo else None
            download_state = self._download_state if same_release_repo else "none"
            download_done = self._download_done if same_release_repo else 0
            download_total = self._download_total if same_release_repo else 0
            download_error = self._download_error if same_release_repo else None
            installing = self._installing
            install_error = self._install_error
            install_started_at = self._install_started_at if installing else None

        state = "idle"
        error = None
        release_doc = None
        asset = None
        newer = False
        if release is not None:
            try:
                newer = app_version.is_newer(release.release.version, self.version)
            except ValueError:
                newer = False
            try:
                asset = release.asset(self.kind)
            except ReleaseError:
                asset = None
            release_doc = {
                "version": release.release.version,
                "notes": release.release.notes,
                "publishedAt": release.published_at,
                "destructive": release.release.destructive,
                "minVersion": release.release.min_version,
                "assetName": asset.name if asset else None,
                "bytes": asset.size if asset else None,
                "pageUrl": release.html_url,
            }
        if installing:
            state = "installing"
            error = install_error
        elif release is not None and not newer:
            # 已是最新:下载目录里可能还留着同版本的包(安装后未清理),
            # 不能据此显示成「已下载,待安装」。
            state = "current"
        elif download_state == "downloading":
            state = "downloading"
        elif download_state == "downloaded":
            state = "downloaded"
        elif check_error:
            state = "error"
            error = check_error
        elif release is not None:
            if asset is None:
                state = "error"
                error = f"这次发布没有提供 {self.kind} 程序包"
            else:
                state = "available"

        backup = self._backup_status()
        return {
            "schema": 1,
            "enabled": bool(repo),
            "repo": repo,
            "currentVersion": self.version,
            "kind": self.kind,
            "installRoot": str(self.install_root),
            "state": state,
            "checkedAt": checked_at,
            "release": release_doc,
            "download": {
                "state": download_state,
                "done": int(download_done),
                "total": int(download_total),
                "error": download_error,
            },
            "backup": backup,
            "lastResult": self._last_result(),
            # 安装开始的时刻:页面刷新后仍能据此判断等待是否已经超时。
            "installStartedAt": install_started_at,
            "error": error,
        }

    def _backup_status(self) -> dict[str, Any] | None:
        """读取 state.json 中记录的上一版备份;路径不存在时视为不可用。"""
        doc = _read_json(self.state_path)
        backup = doc.get("backup") if isinstance(doc, Mapping) else None
        if not isinstance(backup, Mapping):
            return None
        path_value = backup.get("path")
        kind = backup.get("kind")
        version = backup.get("version")
        if not isinstance(path_value, str) or not path_value:
            return None
        path = Path(path_value)
        if not path.exists():
            return None
        if kind != self.kind:
            return None
        return {
            "available": True,
            "version": version if isinstance(version, str) else "",
            "kind": kind,
            "path": str(path),
        }

    def _last_result(self) -> dict[str, Any] | None:
        """读取上一次 helper 结果;坏文件按没有结果处理。"""
        doc = _read_json(self.result_path)
        if not isinstance(doc, Mapping):
            return None
        mode = doc.get("mode")
        if mode not in ("install", "rollback"):
            return None
        return {
            "ok": doc.get("ok") is True,
            "mode": mode,
            "version": doc.get("version") if isinstance(doc.get("version"), str) else "",
            "message": doc.get("message") if isinstance(doc.get("message"), str) else "",
            "at": doc.get("at") if isinstance(doc.get("at"), str) else "",
        }

    def diagnostics_doc(self) -> dict[str, Any]:
        """返回更新状态与上次结果的只读快照,供诊断包脱敏后附带。

        Returns:
            dict: ``state`` 是 ``state.json`` 的内容,``result`` 是
            ``result.json`` 的内容;文件缺失或损坏时为 ``None``。

        复杂度:
            时间/空间 O(两个文件大小)。
        """
        return {
            "state": _read_json(self.state_path),
            "result": _read_json(self.result_path),
        }

    # --- 检查 -----------------------------------------------------------------

    def start_background_check(self) -> None:
        """启动时在后台检查一次;未配置更新源或已在运行时什么都不做。

        检查结果写入状态供页面直接读取,不阻塞服务启动。网络错误由
        :meth:`check` 写入状态,不会让守护线程抛到进程外。

        Returns:
            None

        复杂度:
            时间 O(1),网络与解析在后台线程完成。
        """
        if not self.repo():
            return
        if self._check_thread is not None and self._check_thread.is_alive():
            return
        thread = threading.Thread(
            target=self._background_check,
            name="app-update-check",
            daemon=True,
        )
        self._check_thread = thread
        thread.start()

    def _background_check(self) -> None:
        """后台检查的兜底:意外异常也记进状态,不打断服务。"""
        try:
            self.check()
        except Exception as exc:
            with self._lock:
                self._check_error = f"检查更新失败：{type(exc).__name__}: {exc}"
                self._checked_at = _utc_now()

    def check(self, *, force: bool = False) -> dict[str, Any]:
        """检查 GitHub 是否有新版本;结果按 ``check_ttl`` 缓存。"""
        repo = self.repo()
        if not repo:
            with self._lock:
                self._check_error = None
                self._checked_repo = ""
                self._checked_at = _utc_now()
            return self.status()
        now = time.monotonic()
        if (
            not force
            and self._release is not None
            and self._release_repo == repo
            and now - self._checked_monotonic < self.check_ttl
        ):
            return self.status()

        with self._lock:
            self._check_error = None
        try:
            candidate = self.release_fetcher(
                repo,
                self.opener,
                public_key=self.public_key,
                user_agent=f"LioVault/{self.version}",
                timeout=self.download_timeout,
            )
            if not isinstance(candidate, ReleaseCandidate):
                raise ReleaseError("更新源返回了不认识的结果")
            if (
                candidate.release.min_version
                and app_version.compare_versions(self.version, candidate.release.min_version) < 0
            ):
                raise ReleaseError(
                    f"当前版本 {self.version} 低于这次更新要求的最低版本 "
                    f"{candidate.release.min_version},请先安装中间版本"
                )
        except (ReleaseError, OSError, ValueError, TypeError) as exc:
            with self._lock:
                self._check_error = f"检查更新失败：{exc}"
                self._checked_repo = repo
                self._checked_at = _utc_now()
                self._checked_monotonic = now
            return self.status()

        try:
            total_bytes = candidate.release.asset(self.kind).size
        except ReleaseError:
            total_bytes = 0
        with self._lock:
            self._release = candidate
            self._release_repo = repo
            self._checked_repo = repo
            self._checked_at = _utc_now()
            self._checked_monotonic = now
            self._check_error = None
            self._download_state = "none"
            self._download_done = 0
            self._download_total = total_bytes
            self._download_error = None
            self._download_path = None
        existing = self._existing_download(candidate)
        if existing is not None:
            with self._lock:
                self._download_path = existing
                self._download_state = "downloaded"
                self._download_done = existing.stat().st_size
                self._download_total = existing.stat().st_size
        return self.status()

    def _existing_download(self, candidate: ReleaseCandidate) -> Path | None:
        """检查上次下载是否仍在且摘要一致。"""
        try:
            asset = candidate.release.asset(self.kind)
        except ReleaseError:
            return None
        path = self.download_root / candidate.release.version / _safe_asset_name(asset.name)
        try:
            if path.stat().st_size != asset.size:
                return None
            if _sha256_file(path) != asset.sha256:
                return None
        except OSError:
            return None
        return path

    # --- 下载 -----------------------------------------------------------------

    def download(self) -> dict[str, Any]:
        """启动后台下载;已有下载进行中时直接返回当前状态。"""
        repo = self.repo()
        with self._lock:
            if self._installing:
                raise AppUpdateError(409, "正在安装更新,请等待程序重启")
            already_downloading = self._download_state == "downloading"
            release = self._release if self._release_repo == repo else None
            asset = None
            if not already_downloading:
                if release is None:
                    raise AppUpdateError(409, "请先检查更新")
                try:
                    asset = release.asset(self.kind)
                except ReleaseError as exc:
                    raise AppUpdateError(409, str(exc)) from None
                self._download_state = "downloading"
                self._download_done = 0
                self._download_total = asset.size
                self._download_error = None
                self._download_path = None
                thread = threading.Thread(
                    target=self._download_worker,
                    args=(release, asset),
                    name="app-update-download",
                    daemon=True,
                )
                self._download_thread = thread
                try:
                    thread.start()
                except Exception as exc:
                    self._download_state = "failed"
                    self._download_error = f"下载失败：无法启动下载线程：{exc}"
                    self._download_path = None
                    raise AppUpdateError(500, f"无法启动下载线程：{exc}") from None
        return self.status()

    def _download_worker(self, candidate: ReleaseCandidate, asset: UpdateAsset) -> None:
        """后台下载程序包,校验后原子落盘。"""
        final_path = self.download_root / candidate.release.version / _safe_asset_name(asset.name)
        partial = final_path.with_name(final_path.name + ".part")
        digest = hashlib.sha256()
        written = 0
        try:
            url = candidate.download_url(self.kind)
            request = urllib.request.Request(
                url,
                headers={"Accept": "application/octet-stream", "User-Agent": f"LioVault/{self.version}"},
                method="GET",
            )
            try:
                response = self.opener.open(request, timeout=self.download_timeout)
            except TypeError:
                response = self.opener.open(request)
            with response:
                final_path.parent.mkdir(parents=True, exist_ok=True)
                with open(partial, "wb") as output:
                    while True:
                        chunk = response.read(DOWNLOAD_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > asset.size:
                            raise AppUpdateError(502, "程序包超过更新清单声明的大小")
                        digest.update(chunk)
                        output.write(chunk)
                        with self._lock:
                            self._download_done = written
                    output.flush()
                    os.fsync(output.fileno())
            if written != asset.size:
                raise AppUpdateError(
                    502, f"程序包大小不符:清单 {asset.size},实际 {written}"
                )
            actual = digest.hexdigest()
            if actual != asset.sha256:
                raise AppUpdateError(502, "程序包 SHA-256 与更新清单不一致")
            os.replace(partial, final_path)
            with self._lock:
                self._download_state = "downloaded"
                self._download_done = written
                self._download_total = asset.size
                self._download_path = final_path
                self._download_error = None
        except Exception as exc:
            reason = getattr(exc, "reason", None) or str(exc)
            with self._lock:
                self._download_state = "failed"
                self._download_error = f"下载失败：{reason}"
                self._download_path = None
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)

    # --- 安装与回滚 -----------------------------------------------------------

    def install(self, confirm: str) -> dict[str, Any]:
        """校验后启动外部 helper 安装新版本。"""
        repo = self.repo()
        with self._lock:
            if self._installing:
                raise AppUpdateError(409, "正在安装更新")
            release = self._release if self._release_repo == repo else None
            if release is None:
                raise AppUpdateError(409, "请先检查更新")
            if confirm != release.release.version:
                raise AppUpdateError(400, "confirm 必须是更新清单里的版本号")
            # 同版本允许「重新安装」:上次安装失败或程序文件损坏时,用已下载并
            # 校验过的同版本包覆盖修复。更低版本仍然拒绝。
            same_version = (
                app_version.compare_versions(release.release.version, self.version) == 0
            )
            if not same_version and not app_version.is_newer(
                release.release.version, self.version
            ):
                raise AppUpdateError(409, "当前已经是最新版本")
            try:
                asset = release.asset(self.kind)
            except ReleaseError as exc:
                raise AppUpdateError(409, str(exc)) from None
            download_path = self._download_path
            if self._download_state != "downloaded" or download_path is None:
                raise AppUpdateError(409, "请先下载更新包")
            if not download_path.is_file():
                raise AppUpdateError(409, "下载好的更新包不见了,请重新下载")
            if download_path.stat().st_size != asset.size or _sha256_file(download_path) != asset.sha256:
                raise AppUpdateError(409, "更新包校验失败,请重新下载")
            self._installing = True
            self._install_error = None
            self._install_started_at = _utc_now()

        staged: Path | None = None
        try:
            staged, backup = self._prepare_install(release, asset, download_path)
            command = self._helper_command(
                mode="install",
                staged=staged,
                backup=backup,
                version=release.release.version,
            )
            self._write_backup_state(backup, self.version)
            self.spawn(command, cwd=self._helper_cwd(), env=self._helper_env())
        except Exception as exc:
            # 包含未预期的异常(例如 helper 准备阶段的 AttributeError):
            # 必须复位安装标志,否则界面会永远停在「正在安装」,重试还会 409。
            if staged is not None:
                # 源码/文件夹版是目录,单文件版是暂存 exe,两种都要清掉。
                if staged.is_dir():
                    _remove_tree(staged)
                else:
                    with contextlib.suppress(OSError):
                        staged.unlink()
            message = f"准备安装失败：{_describe_error(exc)}"
            with self._lock:
                self._installing = False
                self._install_error = message
            raise AppUpdateError(500, message) from None

        self._request_shutdown()
        return self.status()

    def rollback(self, confirm: str) -> dict[str, Any]:
        """把上一版备份换回安装目录,然后重启。"""
        if confirm != "rollback":
            raise AppUpdateError(400, "confirm 必须是 rollback")
        with self._lock:
            if self._installing:
                raise AppUpdateError(409, "正在安装更新")
            backup_doc = self._backup_status_locked()
        if backup_doc is None:
            raise AppUpdateError(409, "没有可回滚的上一版")
        backup_path = Path(backup_doc["path"])
        if backup_doc.get("kind") != self.kind:
            raise AppUpdateError(409, "上一版备份的发行形态与当前程序不一致")

        with self._lock:
            self._installing = True
            self._install_error = None
            self._install_started_at = _utc_now()

        try:
            target, staged, failed_backup = self._prepare_rollback(backup_path)
            command = self._helper_command(
                mode="rollback",
                staged=staged,
                backup=failed_backup,
                version=str(backup_doc.get("version") or ""),
                target=target,
            )
            self.spawn(command, cwd=self._helper_cwd(), env=self._helper_env())
        except Exception as exc:
            message = f"准备回滚失败：{_describe_error(exc)}"
            with self._lock:
                self._installing = False
                self._install_error = message
            raise AppUpdateError(500, message) from None

        self._request_shutdown()
        return self.status()

    def _backup_status_locked(self) -> dict[str, Any] | None:
        """在不重复加锁的上下文里读取备份。"""
        return self._backup_status()

    def _source_zip_ok(self, path: Path) -> bool:
        """确认源码包能被 zipfile 打开。"""
        try:
            with zipfile.ZipFile(path) as archive:
                return bool(archive.namelist())
        except (OSError, zipfile.BadZipFile):
            return False

    def _prepare_install(
        self, candidate: ReleaseCandidate, asset: UpdateAsset, download_path: Path
    ) -> tuple[Path, Path]:
        """把下载包放到安装目录同卷的暂存位置,返回 (staged, backup)。"""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        unique = uuid.uuid4().hex[:8]
        if self.kind == "source":
            if not self.install_root.is_dir():
                raise AppUpdateError(500, f"源码安装目录不存在: {self.install_root}")
            for relative in _REQUIRED_SOURCE_FILES:
                if not (self.install_root / relative).is_file():
                    raise AppUpdateError(
                        500, f"当前源码目录结构不完整,缺少 {relative}"
                    )
            staged = self.install_root.parent / f".liovault-update-{unique}"
            backup = self.install_root.parent / (
                f"{self.install_root.name}.backup-{self.version}-{stamp}-{unique}"
            )
            _remove_tree(staged)
            staged.mkdir(parents=True, exist_ok=False)
            try:
                _safe_extract_zip(download_path, staged)
                source_root = _find_source_root(staged)
            except (AppUpdateError, OSError, zipfile.BadZipFile) as exc:
                _remove_tree(staged)
                raise AppUpdateError(400, f"解压源码包失败：{exc}") from None
            _promote_extracted_root(staged, source_root)
            return staged, backup

        if self.target_path is None:
            raise AppUpdateError(500, "冻结态缺少当前 exe 路径,无法安装")
        if not self.target_path.is_file():
            raise AppUpdateError(500, f"当前程序不存在: {self.target_path}")
        layout = app_version.frozen_layout()
        if asset.name.lower().endswith(".zip"):
            # onedir 程序包(zip):整目录替换。单文件安装不能走这条路:
            # 便携模式下库就放在 exe 同目录,整目录搬走会弄丢库位置,
            # 首次迁移到文件夹形态必须手动安装一次。
            if layout != "onedir":
                raise AppUpdateError(
                    400,
                    "下载的是文件夹版程序包,当前是单文件安装,请先手动安装文件夹版",
                )
            install_dir = self.target_path.parent
            staged = install_dir.parent / f".liovault-update-{unique}"
            backup = install_dir.parent / (
                f"{install_dir.name}.backup-{self.version}-{stamp}-{unique}"
            )
            _remove_tree(staged)
            staged.mkdir(parents=True, exist_ok=False)
            try:
                _safe_extract_zip(download_path, staged)
                program_root = _find_onedir_root(staged)
                _promote_extracted_root(staged, program_root)
            except (AppUpdateError, OSError, zipfile.BadZipFile) as exc:
                _remove_tree(staged)
                if isinstance(exc, AppUpdateError):
                    raise
                raise AppUpdateError(400, f"解压程序包失败：{exc}") from None
            exes = _root_exes(staged)
            if len(exes) != 1:
                _remove_tree(staged)
                raise AppUpdateError(400, "程序包结构不对,根目录必须恰好含一个 exe")
            if exes[0].name != self.target_path.name:
                # 重启命令按当前 exe 名构造,包内 exe 改名对齐。
                exes[0].rename(staged / self.target_path.name)
            return staged, backup
        if layout == "onedir":
            raise AppUpdateError(
                400,
                "下载的是单文件程序包,当前是文件夹安装,请下载文件夹版更新包",
            )
        staged = self.target_path.parent / f".liovault-update-{unique}.exe"
        backup = self.target_path.with_name(
            f"{self.target_path.name}.backup-{self.version}-{stamp}-{unique}"
        )
        try:
            _copy_file(download_path, staged)
            with open(staged, "rb") as stream:
                if stream.read(2) != b"MZ":
                    raise AppUpdateError(400, "下载的 exe 不是有效的 Windows 程序")
        except (OSError, AppUpdateError):
            with contextlib.suppress(OSError):
                staged.unlink(missing_ok=True)
            raise
        return staged, backup

    def _prepare_rollback(self, backup_path: Path) -> tuple[Path, Path, Path]:
        """返回 (target, staged, failed_backup)。"""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        unique = uuid.uuid4().hex[:8]
        if self.kind == "source":
            target = self.install_root
            failed = target.parent / (
                f"{target.name}.failed-{self.version}-{stamp}-{unique}"
            )
            return target, backup_path, failed
        if self.target_path is None:
            raise AppUpdateError(500, "冻结态缺少当前 exe 路径,无法回滚")
        if backup_path.is_dir():
            # onedir 回滚:备份与当前安装都是整目录,helper 按目录替换。
            install_dir = self.target_path.parent
            failed = install_dir.parent / (
                f"{install_dir.name}.failed-{self.version}-{stamp}-{unique}"
            )
            return install_dir, backup_path, failed
        failed = self.target_path.with_name(
            f"{self.target_path.name}.failed-{self.version}-{stamp}-{unique}"
        )
        return self.target_path, backup_path, failed

    def _helper_cwd(self) -> Path:
        """helper 的工作目录必须位于安装目录之外。"""
        return self._outside_install_cwd()

    def _outside_install_cwd(self) -> Path:
        """返回一个不在安装目录内的现存工作目录。"""
        try:
            current = Path.cwd().resolve()
        except OSError:
            current = None
        if current is not None and not _is_within_path(current, self.install_root):
            return current
        # 便携模式的数据根就是安装目录本身，不能再回退到它。
        for candidate in (
            self.data_root,
            Path(tempfile.gettempdir()),
            self.install_root.parent,
        ):
            if candidate.is_dir() and not _is_within_path(candidate, self.install_root):
                return candidate
        return self.install_root.parent

    def _helper_env(self) -> dict[str, str] | None:
        """源码态让 helper 能导入当前安装目录里的模块。"""
        if self.kind != "source":
            return None
        env = dict(os.environ)
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            str(self.install_root) + (os.pathsep + existing if existing else "")
        )
        return env

    def _helper_root(self) -> Path:
        """返回更新助手的复制与运行根目录，必须位于安装目录之外。

        常规安装沿用数据目录下的 ``updates/helpers``；便携模式的数据根就是
        安装目录本身，复制进去后运行中的助手会占住即将整体替换的目录，
        因此改放到系统临时目录下的独立目录。

        Returns:
            Path: 助手目录的父目录，可能尚不存在。

        复杂度:
            O(路径长度) 时间与空间。
        """
        if not _is_within_path(self.helpers_root, self.install_root):
            return self.helpers_root
        base = Path(tempfile.gettempdir())
        if _is_within_path(base, self.install_root):
            base = self.install_root.parent
        return base / f"liovault-update-helper-{uuid.uuid4().hex[:12]}"

    def _prepare_helper_exe(self) -> Path:
        """准备独立运行的 helper exe;onedir 形态要连 _internal 一起带上。"""
        exe_src = Path(sys.executable).resolve()
        root = self._helper_root()
        root.mkdir(parents=True, exist_ok=True)
        if app_version.frozen_layout() != "onedir":
            helper = root / f"helper-{uuid.uuid4().hex[:12]}.exe"
            _copy_file(exe_src, helper)
            return helper
        helper_dir = root / f"helper-{uuid.uuid4().hex[:12]}"
        helper_dir.mkdir(parents=True, exist_ok=False)
        helper = helper_dir / exe_src.name
        try:
            _copy_file(exe_src, helper)
            internal_src = exe_src.parent / "_internal"
            if internal_src.is_dir():
                shutil.copytree(
                    internal_src, helper_dir / "_internal", copy_function=_link_or_copy
                )
        except BaseException:
            # 复制失败就清掉半成品,否则留在助手目录下只会越积越多。
            shutil.rmtree(helper_dir, ignore_errors=True)
            raise
        return helper

    def _helper_command(
        self,
        *,
        mode: str,
        staged: Path,
        backup: Path,
        version: str,
        target: Path | None = None,
    ) -> list[str]:
        """构造 helper 命令行。"""
        target_path = target if target is not None else (
            self.install_root if self.kind == "source" else self.target_path
        )
        if (
            target is None
            and self.kind == "frozen"
            and self.target_path is not None
            and staged.is_dir()
        ):
            # onedir 安装:替换目标是 exe 所在的程序文件夹,不是 exe 文件本身。
            target_path = self.target_path.parent
        if target_path is None:
            raise AppUpdateError(500, "缺少更新目标路径")
        if self.kind == "source":
            executable = [sys.executable, "-m", "collector.cli"]
        else:
            executable = [str(self._prepare_helper_exe())]
        restart = list(self.restart_args)
        if self.kind == "frozen" and restart:
            if target_path.is_dir() and self.target_path is not None:
                restart[0] = str(target_path / self.target_path.name)
            else:
                restart[0] = str(target_path)
        arguments = [
            "update-helper",
            "--mode",
            mode,
            "--kind",
            self.kind,
            "--target",
            str(target_path),
            "--staged",
            str(staged),
            "--backup",
            str(backup),
            "--version",
            version,
            "--result",
            str(self.result_path),
            "--pid",
            str(os.getpid()),
            "--wait",
            "300",
        ]
        if restart:
            arguments += ["--restart", json.dumps(restart, ensure_ascii=False)]
            arguments += ["--cwd", str(self._restart_cwd())]
        return [*executable, *arguments]

    def _restart_cwd(self) -> Path:
        """重启后的工作目录：保留启动时的当前目录，包括安装目录内的子目录。

        helper 在替换前会主动移到安装目录之外，替换完成后再回到这里。源码态
        常用相对 ``--library`` 启动，换掉 cwd 会让参数指向别处；只有原目录在
        替换中消失、helper 启动失败时才退回安装目录外的安全目录。
        """
        try:
            current = Path.cwd().resolve()
        except OSError:
            return self.data_root
        return current if current.is_dir() else self.data_root

    def _write_backup_state(self, backup: Path, version: str) -> None:
        """在启动 helper 前记录备份路径,供重启后的程序展示回滚入口。"""
        _write_json_atomic(
            self.state_path,
            {
                "schema": 1,
                "backup": {
                    "kind": self.kind,
                    "version": version,
                    "path": str(backup),
                    "createdAt": _utc_now(),
                },
            },
        )

    def _request_shutdown(self) -> None:
        """在当前响应返回后让服务退出,把文件锁交给 helper。"""

        def shutdown() -> None:
            time.sleep(0.6)
            try:
                if self.shutdown is not None:
                    self.shutdown()
            except Exception:
                pass

        threading.Thread(target=shutdown, name="app-update-shutdown", daemon=True).start()
