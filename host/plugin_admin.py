"""插件管理 API 的状态汇总与安装操作。"""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

from core.identity import PLUGIN_KEY_ID
from core.plugins import PLUGIN_META_NAME, PluginError, is_link, parse_manifest
from core.version import compare_versions
from host.plugin_install import install_plugin_package, remove_plugin

_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_WINDOWS_PATH = re.compile(r"(?i)(?<![\w])(?:[a-z]:[\\/]|\\\\)[^\s,;)]*")


class PluginAdminError(RuntimeError):
    """插件管理所需的宿主服务未装配。"""


def _safe_error(message: object, roots: tuple[tuple[Path | None, str], ...]) -> str:
    """把插件管理器诊断里的根目录替换成发布树相对名称。"""
    text = str(message)
    for root, alias in roots:
        if root is None:
            continue
        variants = {str(root)}
        with contextlib.suppress(OSError):
            variants.add(str(root.resolve()))
        for value in sorted(variants, key=len, reverse=True):
            text = re.sub(
                re.escape(value),
                alias,
                text,
                flags=re.IGNORECASE if os.name == "nt" else 0,
            )
    return _WINDOWS_PATH.sub("[本机路径]", text)


def _scan_root(
    root: Path | None,
    alias: str,
    errors: list[str],
) -> dict[str, Path]:
    """列出一个插件根目录中可读取清单的安全目录。"""
    if root is None:
        return {}
    if is_link(root):
        errors.append(f"{alias}: 插件根目录不能是链接")
        return {}
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        errors.append(f"{alias}: 无法扫描插件目录 ({type(exc).__name__})")
        return {}

    found: dict[str, Path] = {}
    for child in children:
        if child.name.startswith((".", "_")):
            continue
        if is_link(child):
            errors.append(f"{alias}/{child.name}: 插件目录不能是链接")
            continue
        try:
            if not child.is_dir():
                continue
        except OSError as exc:
            errors.append(f"{alias}/{child.name}: 无法检查插件目录 ({type(exc).__name__})")
            continue
        if not _PLUGIN_ID.fullmatch(child.name):
            metadata = child / PLUGIN_META_NAME
            if metadata.exists() or is_link(metadata):
                errors.append(f"{alias}/{child.name}: 插件目录名不是有效 id")
            continue
        metadata = child / PLUGIN_META_NAME
        if metadata.exists() or is_link(metadata):
            found[child.name] = metadata
    return found


def _read_metadata(
    path: Path | None,
    plugin_id: str,
    alias: str,
    app_version: str,
    errors: list[str],
) -> tuple[str | None, str | None]:
    """独立解析一份清单，失败时记录相对路径诊断并返回空版本。"""
    if path is None:
        return None, None
    label = f"{alias}/{plugin_id}/{PLUGIN_META_NAME}"
    if is_link(path):
        errors.append(f"{label}: 清单不能是链接")
        return None, None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeError) as exc:
        errors.append(f"{label}: 无法读取 ({type(exc).__name__})")
        return None, None
    except ValueError as exc:
        errors.append(f"{label}: 无法解析 ({type(exc).__name__}: {exc})")
        return None, None
    try:
        manifest = parse_manifest(
            document,
            label=label,
            expected_id=plugin_id,
            app_version=app_version,
        )
    except PluginError as exc:
        errors.append(str(exc))
        return None, None
    return manifest.version, manifest.name


def list_plugins(manager, *, local: bool, repository=None, force: bool = False) -> dict:
    """汇总内置、已安装与当前生效插件状态。"""
    if manager is None:
        raise PluginAdminError("本实例未装配插件管理器")

    app_version = manager.app_version
    scan_errors: list[str] = []
    bundled_paths = _scan_root(
        manager.games_root,
        "games",
        errors=scan_errors,
    )
    installed_paths = _scan_root(
        manager.installed_root,
        "plugins",
        errors=scan_errors,
    )
    active_plugins = manager.plugins()
    plugin_ids = set(bundled_paths) | set(installed_paths)
    plugin_ids.update(plugin.id for plugin in active_plugins)

    safe_roots = (
        (manager.games_root, "games"),
        (manager.installed_root, "plugins"),
    )
    manager_errors = [
        _safe_error(error, safe_roots)
        for error in getattr(manager, "errors", ())
    ]
    safe_scan_errors = [_safe_error(error, safe_roots) for error in scan_errors]
    errors = list(dict.fromkeys(manager_errors + safe_scan_errors))

    entries: list[dict] = []
    for plugin_id in sorted(plugin_ids):
        bundled_version, bundled_name = _read_metadata(
            bundled_paths.get(plugin_id),
            plugin_id,
            "games",
            app_version,
            errors,
        )
        installed_version, installed_name = _read_metadata(
            installed_paths.get(plugin_id),
            plugin_id,
            "plugins",
            app_version,
            errors,
        )
        active = manager.get(plugin_id)
        active_version = active.version if active is not None else None
        active_source = (
            ("dev" if active.dev else ("bundled" if active.bundled else "installed"))
            if active is not None
            else None
        )
        installed_is_older = bool(
            installed_version is not None
            and bundled_version is not None
            and compare_versions(installed_version, bundled_version) < 0
        )
        if active_source == "dev":
            pending_restart = False
        elif installed_version is None:
            pending_restart = active_source == "installed"
        elif installed_is_older:
            pending_restart = False
        elif active_source == "installed" and active_version is not None:
            pending_restart = compare_versions(installed_version, active_version) != 0
        else:
            pending_restart = True

        if active_source == "dev":
            note = "从开发目录加载，不参与安装与移除。"
        elif installed_is_older:
            note = "已安装版本低于内置版本，不会启用。"
        elif pending_restart and installed_version is not None:
            note = "已安装新版本；重新载入插件后生效。"
        elif pending_restart:
            note = (
                "已移除；重新载入后恢复内置版本。"
                if bundled_version is not None
                else "已移除；重新载入后不再加载。"
            )
        else:
            note = None

        active_name = active.name if active is not None else None
        entries.append({
            "id": plugin_id,
            "name": active_name or installed_name or bundled_name or plugin_id,
            "bundledVersion": bundled_version,
            "installedVersion": installed_version,
            "activeVersion": active_version,
            "activeSource": active_source,
            "pendingRestart": pending_restart,
            "note": note,
        })

    return {
        "local": bool(local),
        "appVersion": app_version,
        "plugins": entries,
        "errors": errors,
        "repository": repository.snapshot(force=force) if repository is not None else None,
    }


def install_plugin(manager, package_path: str) -> dict:
    """安装签名插件包，并返回不含本机路径的 API 文档。"""
    if manager is None:
        raise PluginAdminError("本实例未装配插件管理器")
    if manager.installed_root is None:
        raise PluginAdminError("本实例未配置插件安装目录")
    result = install_plugin_package(
        package_path,
        manager.installed_root,
        public_key=manager.public_key,
        app_version=manager.app_version,
    )
    manager.refresh()
    return {
        "ok": True,
        "id": result["id"],
        "version": result["version"],
        "restartRequired": False,
        "source": "offline",
        "keyId": getattr(manager, "plugin_key_id", PLUGIN_KEY_ID),
    }


def install_remote_plugin(manager, repository, plugin_id: str, version: str) -> dict:
    """安装在线仓库指定版本，并省略安装器内部路径。"""
    if manager is None:
        raise PluginAdminError("本实例未装配插件管理器")
    if manager.installed_root is None:
        raise PluginAdminError("本实例未配置插件安装目录")
    if repository is None:
        raise PluginAdminError("本实例未装配在线插件仓库")
    result = repository.install(manager, plugin_id, version)
    manager.refresh()
    return {
        "ok": True,
        "id": result["id"],
        "version": result["version"],
        "restartRequired": False,
        "source": "repository",
        "keyId": getattr(manager, "plugin_key_id", PLUGIN_KEY_ID),
    }


def remove_installed_plugin(manager, plugin_id: str) -> dict:
    """移除已安装插件，并返回不含本机路径的 API 文档。"""
    if manager is None:
        raise PluginAdminError("本实例未装配插件管理器")
    if manager.installed_root is None:
        raise PluginAdminError("本实例未配置插件安装目录")
    result = remove_plugin(plugin_id, manager.installed_root)
    manager.refresh()
    return {"ok": True, "id": result["id"], "restartRequired": False}


__all__ = [
    "PluginAdminError",
    "install_plugin",
    "install_remote_plugin",
    "list_plugins",
    "remove_installed_plugin",
]
