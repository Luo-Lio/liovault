"""在线游戏插件索引读取、缓存与签名包下载。"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from core.identity import PLUGIN_KEY_ID
from core.plugins import PLUGIN_API_VERSION, PluginError, parse_manifest
from core.version import APP_VERSION, compare_versions
from host.plugin_install import MAX_PLUGIN_BYTES, install_plugin_package

PLUGIN_INDEX_SCHEMA = 1
MAX_PLUGIN_INDEX_BYTES = 2 * 1024 * 1024
PLUGIN_REPOSITORY_CACHE_SECONDS = 300.0
PLUGIN_REPOSITORY_FAILURE_CACHE_SECONDS = 30.0
_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CHUNK_SIZE = 1024 * 1024


class PluginRepositoryError(RuntimeError):
    """在线插件索引、兼容性或下载失败。"""


def _valid_https_zip_url(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and parsed.path.lower().endswith(".zip")
            and not parsed.fragment
        )
    except ValueError:
        return False


def _version_record(raw: dict, label: str, app_version: str) -> dict:
    """校验一条历史版本记录，并补充兼容状态。"""
    version = raw.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise PluginRepositoryError(f"在线插件清单 {label}.version 必须是三段数字版本。")
    api_version = raw.get("apiVersion")
    if isinstance(api_version, bool) or not isinstance(api_version, int) or api_version < 1:
        raise PluginRepositoryError(f"在线插件清单 {label}.apiVersion 必须是正整数。")
    min_app_version = raw.get("minAppVersion")
    if not isinstance(min_app_version, str) or not _VERSION.fullmatch(min_app_version):
        raise PluginRepositoryError(
            f"在线插件清单 {label}.minAppVersion 必须是三段数字版本。"
        )
    url = raw.get("url")
    if not _valid_https_zip_url(url):
        raise PluginRepositoryError(f"在线插件清单 {label}.url 必须是指向 zip 的 HTTPS 地址。")
    digest = raw.get("sha256")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise PluginRepositoryError(f"在线插件清单 {label}.sha256 必须是 64 位小写十六进制。")
    size = raw.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_PLUGIN_BYTES:
        raise PluginRepositoryError(
            f"在线插件清单 {label}.size 必须是 1 至 {MAX_PLUGIN_BYTES} 之间的正整数。"
        )
    notes = raw.get("notes")
    if "notes" in raw and not isinstance(notes, str):
        raise PluginRepositoryError(f"在线插件清单 {label}.notes 必须是字符串。")
    channel = raw.get("channel", "stable")
    if channel not in {"stable", "canary"}:
        raise PluginRepositoryError(
            f"在线插件清单 {label}.channel 只能是 stable 或 canary。"
        )
    yanked = raw.get("yanked", False)
    if not isinstance(yanked, bool):
        raise PluginRepositoryError(f"在线插件清单 {label}.yanked 必须是布尔值。")
    yanked_reason = raw.get("yankedReason")
    if "yankedReason" in raw and (
        not isinstance(yanked_reason, str) or not yanked_reason.strip()
    ):
        raise PluginRepositoryError(
            f"在线插件清单 {label}.yankedReason 必须是非空字符串。"
        )

    compatible = api_version == PLUGIN_API_VERSION and compare_versions(
        min_app_version, app_version
    ) <= 0
    if api_version != PLUGIN_API_VERSION:
        reason = (
            f"插件 API 版本 {api_version} 与当前主程序不兼容"
            f"（当前支持 {PLUGIN_API_VERSION}）"
        )
    elif not compatible:
        reason = f"需要主程序 {min_app_version} 或更高版本，当前 {app_version}"
    else:
        reason = None
    record = {
        "version": version,
        "apiVersion": api_version,
        "minAppVersion": min_app_version,
        "url": url,
        "sha256": digest,
        "size": size,
        "compatible": compatible,
        "reason": reason,
    }
    if notes is not None:
        record["notes"] = notes
    if channel != "stable":
        record["channel"] = channel
    if yanked:
        record["yanked"] = True
    if yanked_reason is not None:
        record["yankedReason"] = yanked_reason.strip()
    return record


def _parse_versions(raw: dict, label: str, app_version: str) -> list[dict] | None:
    """解析可选的 ``versions`` 历史；缺省返回 ``None`` 表示旧版单版本清单。"""
    if "versions" not in raw:
        return None
    source = raw["versions"]
    if not isinstance(source, list) or not source:
        raise PluginRepositoryError(f"在线插件清单 {label}.versions 必须是非空数组。")
    versions: list[dict] = []
    seen: set[str] = set()
    for sub_index, item in enumerate(source):
        sub_label = f"{label}.versions[{sub_index}]"
        if not isinstance(item, dict):
            raise PluginRepositoryError(f"在线插件清单 {sub_label} 必须是对象。")
        record = _version_record(item, sub_label, app_version)
        if record["version"] in seen:
            raise PluginRepositoryError(
                f"在线插件清单 {label}.versions 包含重复版本 {record['version']}。"
            )
        seen.add(record["version"])
        versions.append(record)
    versions.sort(key=lambda item: _version_key(item["version"]), reverse=True)
    return versions


def _version_key(value: str) -> tuple[int, int, int]:
    parts = value.split(".")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _top_record(raw: dict, label: str, app_version: str) -> dict:
    """校验顶层推荐版本；顶层不允许携带撤回或预发布标记。"""
    if "channel" in raw or "yanked" in raw or "yankedReason" in raw:
        raise PluginRepositoryError(
            f"在线插件清单 {label} 顶层不能带 channel、yanked 或 yankedReason。"
        )
    return _version_record(raw, label, app_version)


def parse_plugin_index(doc: object, app_version: str = APP_VERSION) -> list[dict]:
    """校验 schema 1 在线插件索引，并补充本程序的兼容状态。"""
    if not isinstance(doc, dict):
        raise PluginRepositoryError("在线插件清单必须是 JSON 对象。")
    schema = doc.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != PLUGIN_INDEX_SCHEMA:
        raise PluginRepositoryError("在线插件清单 schema 不受支持（需要 1）。")
    if "keyId" in doc and doc["keyId"] != PLUGIN_KEY_ID:
        raise PluginRepositoryError("在线插件清单的签名密钥标识与受信插件仓库不匹配。")
    source = doc.get("plugins")
    if not isinstance(source, list):
        raise PluginRepositoryError("在线插件清单的 plugins 必须是数组。")
    if not isinstance(app_version, str) or not _VERSION.fullmatch(app_version):
        raise PluginRepositoryError("当前主程序版本格式无效，无法检查插件兼容性。")

    records: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(source):
        label = f"plugins[{index}]"
        if not isinstance(raw, dict):
            raise PluginRepositoryError(f"在线插件清单 {label} 必须是对象。")
        plugin_id = raw.get("id")
        if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
            raise PluginRepositoryError(f"在线插件清单 {label}.id 格式无效。")
        if plugin_id in seen:
            raise PluginRepositoryError(f"在线插件清单包含重复 id：{plugin_id}。")
        seen.add(plugin_id)

        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise PluginRepositoryError(f"在线插件清单 {label}.name 必须是非空字符串。")
        status = raw.get("status", "released")
        if not isinstance(status, str) or status not in {"released", "paused"}:
            raise PluginRepositoryError(
                f"在线插件清单 {label}.status 只能是 released 或 paused。"
            )
        status_note = raw.get("statusNote")
        if "statusNote" in raw and (
            not isinstance(status_note, str) or not status_note.strip()
        ):
            raise PluginRepositoryError(
                f"在线插件清单 {label}.statusNote 必须是非空字符串。"
            )
        status_text = raw.get("statusText")
        if "statusText" in raw and (
            not isinstance(status_text, str) or not status_text.strip()
        ):
            raise PluginRepositoryError(
                f"在线插件清单 {label}.statusText 必须是非空字符串。"
            )

        top = _top_record(raw, label, app_version)
        versions = _parse_versions(raw, label, app_version)
        if versions is None:
            versions = [top]
        else:
            matching = next(
                (item for item in versions if item["version"] == top["version"]),
                None,
            )
            if matching is None:
                raise PluginRepositoryError(
                    f"在线插件清单 {label}.version 必须出现在 versions 中。"
                )
            if matching.get("channel") == "canary" or matching.get("yanked"):
                raise PluginRepositoryError(
                    f"在线插件清单 {label} 的顶层推荐版本不能是预发布或已撤回版本。"
                )
            for key in ("apiVersion", "minAppVersion", "url", "sha256", "size"):
                if matching[key] != top[key]:
                    raise PluginRepositoryError(
                        f"在线插件清单 {label} 与 versions 中同版本的 {key} 不一致。"
                    )

        record = {
            "id": plugin_id,
            "name": name.strip(),
            "status": status,
            **top,
            "versions": versions,
        }
        if status_note is not None:
            record["statusNote"] = status_note.strip()
        if status_text is not None:
            record["statusText"] = status_text.strip()
        records.append(record)
    return records


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _open(request, timeout: float, opener):
    """用注入的 opener 打开请求;没有时走 urllib 默认(系统代理)。"""
    if opener is None:
        return urllib.request.urlopen(request, timeout=timeout)
    return opener.open(request, timeout=timeout)


def _default_fetch_json(url: str, opener=None) -> object:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": f"LioVault/{APP_VERSION}", "Accept": "application/json"},
    )
    try:
        with _open(request, 5, opener) as response:
            final_url = urllib.parse.urlsplit(response.geturl())
            if final_url.scheme != "https":
                raise PluginRepositoryError("在线插件清单重定向到非 HTTPS 地址，已拒绝读取。")
            raw = response.read(MAX_PLUGIN_INDEX_BYTES + 1)
    except PluginRepositoryError:
        raise
    except urllib.error.HTTPError as exc:
        raise PluginRepositoryError(f"在线插件清单请求失败（HTTP {exc.code}）。") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PluginRepositoryError(
            f"在线插件清单读取失败（{type(exc).__name__}），请检查网络后重试。"
        ) from None
    if len(raw) > MAX_PLUGIN_INDEX_BYTES:
        raise PluginRepositoryError("在线插件清单超过 2 MiB 大小上限。")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise PluginRepositoryError("在线插件清单不是有效的 UTF-8 JSON。") from None


def _default_download(
    url: str,
    target: Path,
    max_bytes: int,
    progress: Callable[[int, int | None], None] | None = None,
    opener=None,
) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": f"LioVault/{APP_VERSION}"})
    try:
        with _open(request, 5, opener) as response:
            final_url = urllib.parse.urlsplit(response.geturl())
            if final_url.scheme != "https":
                raise PluginRepositoryError("插件包重定向到非 HTTPS 地址，已拒绝下载。")
            total = 0
            if progress is not None:
                progress(0, max_bytes)
            with target.open("wb") as output:
                while True:
                    chunk = response.read(min(_CHUNK_SIZE, max_bytes - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise PluginRepositoryError("在线插件包超过清单声明大小或 512 MiB 上限。")
                    output.write(chunk)
                    if progress is not None:
                        progress(total, max_bytes)
    except PluginRepositoryError:
        raise
    except urllib.error.HTTPError as exc:
        raise PluginRepositoryError(f"在线插件包下载失败（HTTP {exc.code}）。") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PluginRepositoryError(
            f"在线插件包下载失败（{type(exc).__name__}），请检查网络后重试。"
        ) from None


class PluginRepository:
    """带 5 分钟内存缓存的在线插件仓库客户端。"""

    def __init__(
        self,
        index_url: str,
        *,
        fetch_json: Callable[[str], object] | None = None,
        download: Callable[..., None] | None = None,
        opener=None,
    ) -> None:
        self.index_url = index_url
        # opener 决定清单与插件包的出口(可走代理);自定义取数函数不受影响。
        self._fetch_json = fetch_json or (
            lambda url: _default_fetch_json(url, opener)
        )
        if download is None:
            self._download = lambda url, target, max_bytes, progress=None: _default_download(
                url, target, max_bytes, progress, opener
            )
            self._download_supports_progress = True
        else:
            self._download = download
            self._download_supports_progress = False
        self._lock = threading.Lock()
        self._cached_plugins: list[dict] | None = None
        self._fetched_at: str | None = None
        self._fetched_monotonic: float | None = None
        self._failed_at: float | None = None
        self._last_error: str | None = None

    def snapshot(self, force: bool = False) -> dict:
        """读取清单快照；网络失败时保留上次有效清单并标为 stale。"""
        with self._lock:
            now = time.monotonic()
            if (
                not force
                and self._failed_at is not None
                and now - self._failed_at < PLUGIN_REPOSITORY_FAILURE_CACHE_SECONDS
            ):
                stale = self._cached_plugins is not None
                error = self._last_error
            elif (
                not force
                and self._cached_plugins is not None
                and self._fetched_monotonic is not None
                and now - self._fetched_monotonic < PLUGIN_REPOSITORY_CACHE_SECONDS
            ):
                stale = False
                error = None
            else:
                try:
                    doc = self._fetch_json(self.index_url)
                    plugins = parse_plugin_index(doc)
                except PluginRepositoryError as exc:
                    self._failed_at = time.monotonic()
                    self._last_error = str(exc)
                    stale = self._cached_plugins is not None
                    error = self._last_error
                except Exception as exc:
                    self._failed_at = time.monotonic()
                    self._last_error = (
                        f"在线插件清单读取失败（{type(exc).__name__}），请检查网络后重试。"
                    )
                    stale = self._cached_plugins is not None
                    error = self._last_error
                else:
                    self._cached_plugins = plugins
                    self._fetched_at = _utc_now()
                    self._fetched_monotonic = time.monotonic()
                    self._failed_at = None
                    self._last_error = None
                    stale = False
                    error = None
            plugins_snapshot = self._cached_plugins or []
            fetched_at = self._fetched_at

        return self._snapshot_doc(
            plugins=plugins_snapshot,
            fetched_at=fetched_at,
            stale=stale,
            error=error,
        )

    def _snapshot_doc(
        self,
        *,
        plugins: list[dict],
        fetched_at: str | None,
        stale: bool,
        error: str | None,
    ) -> dict:
        return {
            "url": self.index_url,
            "fetchedAt": fetched_at,
            "stale": stale,
            "error": error,
            "plugins": copy.deepcopy(plugins),
        }

    @staticmethod
    def _check_package_manifest(path: Path, plugin_id: str, version: str, app_version: str) -> None:
        try:
            with zipfile.ZipFile(path) as archive:
                metadata = [item for item in archive.infolist() if item.filename == "plugin.json"]
                if len(metadata) != 1 or metadata[0].file_size > 1024 * 1024:
                    raise PluginRepositoryError("在线插件包缺少有效的根 plugin.json。")
                manifest = parse_manifest(
                    json.loads(archive.read(metadata[0]).decode("utf-8")),
                    app_version=app_version,
                )
        except PluginRepositoryError:
            raise
        except (OSError, UnicodeError, ValueError, zipfile.BadZipFile, PluginError) as exc:
            raise PluginRepositoryError(
                f"在线插件包清单无效（{type(exc).__name__}）。"
            ) from None
        if manifest.id != plugin_id or manifest.version != version:
            raise PluginRepositoryError("在线插件包的 id 或版本与仓库清单不一致。")

    def install(
        self,
        manager,
        plugin_id: str,
        version: str,
        *,
        progress: Callable[[int, int | None], None] | None = None,
        phase: Callable[[str], None] | None = None,
    ) -> dict:
        """下载指定仓库版本，校验摘要后交给现有签名安装器。"""
        if phase is not None:
            phase("checking")
        if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
            raise PluginRepositoryError("插件 id 格式无效。")
        if not isinstance(version, str) or not _VERSION.fullmatch(version):
            raise PluginRepositoryError("插件版本必须是三段数字版本。")
        snapshot = self.snapshot()
        if not snapshot["plugins"] and snapshot["error"]:
            raise PluginRepositoryError(snapshot["error"])
        record = next(
            (item for item in snapshot["plugins"] if item["id"] == plugin_id),
            None,
        )
        if record is None:
            raise PluginRepositoryError(f"在线插件仓库中没有 {plugin_id}。")
        version_record = next(
            (item for item in record.get("versions", []) if item["version"] == version),
            None,
        )
        if version_record is None:
            raise PluginRepositoryError(f"在线插件仓库中没有 {plugin_id} {version}。")
        if version_record.get("yanked"):
            reason = version_record.get("yankedReason")
            suffix = f"：{reason}" if reason else "。"
            raise PluginRepositoryError(
                f"插件 {plugin_id} {version} 已撤回{suffix}"
            )
        if record["status"] != "released":
            note = record.get("statusNote")
            label = record.get("statusText")
            if note:
                raise PluginRepositoryError(f"插件 {plugin_id} 暂不可安装：{note}")
            if label:
                raise PluginRepositoryError(f"插件 {plugin_id} 暂不可安装（{label}）。")
            raise PluginRepositoryError(f"插件 {plugin_id} 当前暂不可安装。")
        if not version_record["compatible"]:
            raise PluginRepositoryError(
                version_record["reason"] or "此插件与当前主程序不兼容。"
            )

        max_bytes = min(version_record["size"], MAX_PLUGIN_BYTES)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(prefix="liovault-plugin-", suffix=".zip", delete=False) as handle:
                temp_path = Path(handle.name)
            if progress is not None:
                progress(0, version_record["size"])
            if phase is not None:
                phase("downloading")
            try:
                if self._download_supports_progress:
                    self._download(
                        version_record["url"],
                        temp_path,
                        max_bytes,
                        progress=progress,
                    )
                else:
                    self._download(version_record["url"], temp_path, max_bytes)
            except PluginRepositoryError:
                raise
            except Exception as exc:
                raise PluginRepositoryError(
                    f"在线插件包下载失败（{type(exc).__name__}），请检查网络后重试。"
                ) from None

            actual_size = temp_path.stat().st_size
            if progress is not None:
                progress(actual_size, version_record["size"])
            if phase is not None:
                phase("verifying")
            if actual_size > max_bytes:
                raise PluginRepositoryError("在线插件包超过清单声明大小或 512 MiB 上限。")
            if actual_size != version_record["size"]:
                raise PluginRepositoryError("在线插件包大小与仓库清单不一致。")
            digest = hashlib.sha256()
            with temp_path.open("rb") as source:
                for chunk in iter(lambda: source.read(_CHUNK_SIZE), b""):
                    digest.update(chunk)
            if digest.hexdigest() != version_record["sha256"]:
                raise PluginRepositoryError("在线插件包 SHA-256 摘要不匹配，已拒绝安装。")

            self._check_package_manifest(
                temp_path, plugin_id, version, manager.app_version
            )
            if phase is not None:
                phase("installing")
            return install_plugin_package(
                temp_path,
                manager.installed_root,
                public_key=manager.public_key,
                app_version=manager.app_version,
            )
        except PluginRepositoryError:
            raise
        except OSError as exc:
            raise PluginRepositoryError(
                f"在线插件包处理失败（{type(exc).__name__}）。"
            ) from None
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)


__all__ = ["PluginRepository", "PluginRepositoryError", "parse_plugin_index"]
