"""签名插件包的安装与移除。

安装只接受 zip 包，并且先在临时目录完成签名、文件清单与路径安全检查，再整体
替换 ``plugins/<id>/``。任何一步失败都保留原插件目录，不把半成品留给加载器。
"""

from __future__ import annotations

import os
import re
import shutil
import time
import zipfile
from pathlib import Path, PurePosixPath

from core.identity import plugin_public_key_bytes
from core.plugins import (
    PLUGIN_META_NAME,
    PluginError,
    is_link,
    load_manifest,
    verify_plugin_tree,
)
from core.version import APP_VERSION, compare_versions

#: 单个插件包解压后的字节上限；防止坏包或压缩炸弹写满磁盘。
MAX_PLUGIN_BYTES = 512 * 1024 * 1024

#: 单个文件字节上限。
MAX_PLUGIN_FILE_BYTES = 128 * 1024 * 1024

#: 与 ``core.plugins`` 一致的插件 id 规则；移除接口不能接受 ``.`` 之类路径名。
_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")


class PluginInstallError(RuntimeError):
    """插件安装或移除失败。"""


def _safe_member(name: str) -> PurePosixPath:
    """校验 zip 条目名并返回 POSIX 相对路径。"""
    if not name or name.startswith("/") or "\\" in name:
        raise PluginInstallError(f"插件包含非法路径: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise PluginInstallError(f"插件包含非法路径: {name!r}")
    if any(":" in part for part in path.parts):
        raise PluginInstallError(f"插件路径不能包含冒号: {name!r}")
    return path


def _extract_package(archive: zipfile.ZipFile, target: Path) -> None:
    """把 zip 安全解压到空目录。

    Args:
        archive: 已打开的插件包。
        target: 解压目标目录。

    Raises:
        PluginInstallError: 路径越界、符号链接、重复条目、超大文件或解压失败。

    复杂度:
        时间 O(包总字节数),空间 O(单个文件块)。
    """
    total = 0
    seen: set[str] = set()
    for info in archive.infolist():
        relative = _safe_member(info.filename)
        name = relative.as_posix()
        if name in seen:
            raise PluginInstallError(f"插件包含重复条目: {name}")
        seen.add(name)
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise PluginInstallError(f"插件包不能包含符号链接: {name}")
        if info.is_dir():
            continue
        if info.file_size > MAX_PLUGIN_FILE_BYTES:
            raise PluginInstallError(f"插件文件过大: {name}")
        total += info.file_size
        if total > MAX_PLUGIN_BYTES:
            raise PluginInstallError("插件包解压后超过大小上限")
        destination = target.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with archive.open(info) as source, destination.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
        except (OSError, zipfile.BadZipFile) as exc:
            raise PluginInstallError(f"解压插件文件失败: {name}: {exc}") from None


def extract_plugin_package(package: str | Path, target: str | Path) -> None:
    """把插件 zip 安全解压到目标目录。

    Args:
        package: 插件 zip 路径。
        target: 解压目标目录；必须为空或不存在。

    Raises:
        PluginInstallError: 包不可读、路径越界、含链接、重复条目或超大。

    复杂度:
        时间 O(包总字节数),空间 O(包解压大小)。
    """
    source = Path(package)
    destination = Path(target)
    try:
        destination.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PluginInstallError(f"无法创建解压目录 {destination}: {exc}") from None
    try:
        with zipfile.ZipFile(source) as archive:
            _extract_package(archive, destination)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PluginInstallError(f"插件包无法读取: {exc}") from None


def install_plugin_package(
    package: str | Path,
    plugins_root: str | Path,
    *,
    public_key: bytes | None = None,
    app_version: str = APP_VERSION,
    force: bool = False,
) -> dict:
    """安装或更新一个已签名的插件 zip 包。

    Args:
        package: 插件 zip 路径。
        plugins_root: 可写插件根目录。
        public_key: 可注入的插件 Ed25519 公钥；``None`` 时用 ``PLUGIN_PUBLIC_KEY``。
        app_version: 当前主程序版本，用于检查插件兼容性。
        force: 允许覆盖同版本或更旧版本；默认拒绝降级。

    Returns:
        dict: ``{"id": str, "version": str, "path": str, "replaced": bool}``。

    Raises:
        PluginInstallError: 包不可读、路径不安全、签名/哈希不对、版本更低或写盘失败。

    复杂度:
        时间 O(包总字节数 + 插件文件数),空间 O(包解压大小)。
    """
    source = Path(package)
    trusted_key = public_key if public_key is not None else plugin_public_key_bytes()
    if not source.is_file():
        raise PluginInstallError(f"插件包不存在: {source}")
    root = Path(plugins_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PluginInstallError(f"无法创建插件目录 {root}: {exc}") from None
    token = f"{os.getpid()}-{time.time_ns()}"
    temp = root / f".install-{token}"
    backup = root / f".backup-{token}"
    target: Path | None = None
    replaced = False
    try:
        extract_plugin_package(source, temp)
        try:
            manifest = load_manifest(
                temp / PLUGIN_META_NAME,
                app_version=app_version,
            )
            verify_plugin_tree(temp, manifest, public_key=trusted_key)
        except PluginError as exc:
            raise PluginInstallError(str(exc)) from None
        target = root / manifest.id
        if target.exists() or is_link(target):
            if is_link(target):
                raise PluginInstallError(f"插件目录不能是链接: {target}")
            try:
                current = load_manifest(
                    target / PLUGIN_META_NAME,
                    expected_id=manifest.id,
                    app_version=app_version,
                )
            except PluginError:
                if not force:
                    raise PluginInstallError(
                        f"已存在无法识别的插件目录 {target};使用 --force 覆盖"
                    ) from None
            else:
                try:
                    newer_or_equal = compare_versions(
                        manifest.version, current.version
                    ) >= 0
                except ValueError as exc:
                    raise PluginInstallError(f"插件版本无法比较: {exc}") from None
                if not newer_or_equal and not force:
                    raise PluginInstallError(
                        f"插件版本 {manifest.version} 低于已安装的 {current.version};"
                        "使用 --force 强制降级"
                    )
                if manifest.version == current.version and not force:
                    raise PluginInstallError(
                        f"插件 {manifest.id} {manifest.version} 已安装;使用 --force 重装"
                    )
            os.replace(target, backup)
            replaced = True
        os.replace(temp, target)
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        return {
            "id": manifest.id,
            "version": manifest.version,
            "path": str(target),
            "replaced": replaced,
        }
    except PluginInstallError:
        raise
    except OSError as exc:
        raise PluginInstallError(f"安装插件失败: {exc}") from None
    finally:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        if backup.exists() and target is not None:
            # 新目录没换上去时把旧目录还回去;换上去后这里通常已不存在。
            if not target.exists():
                os.replace(backup, target)
            else:
                shutil.rmtree(backup, ignore_errors=True)


def remove_plugin(plugin_id: str, plugins_root: str | Path) -> dict:
    """移除一个已安装插件，返回被删目录。

    Args:
        plugin_id: 插件 id。
        plugins_root: 可写插件根目录。

    Returns:
        dict: ``{"id": str, "path": str}``。

    Raises:
        PluginInstallError: id 非法、不存在或删除失败。

    复杂度:
        时间 O(插件文件数),空间 O(1)。
    """
    if not isinstance(plugin_id, str) or not _PLUGIN_ID.fullmatch(plugin_id):
        raise PluginInstallError(f"插件 id 非法: {plugin_id!r}")
    root = Path(plugins_root)
    target = root / plugin_id
    if is_link(target):
        raise PluginInstallError(f"插件目录不能是链接: {target}")
    if not target.is_dir():
        raise PluginInstallError(f"插件未安装: {plugin_id}")
    trash = root / f".remove-{plugin_id}-{time.time_ns()}"
    try:
        os.replace(target, trash)
    except OSError as exc:
        raise PluginInstallError(f"移除插件失败: {exc}") from None
    try:
        shutil.rmtree(trash)
    except OSError as exc:
        raise PluginInstallError(
            f"插件已移出但目录清理失败，可稍后删除 {trash}: {exc}"
        ) from None
    return {"id": plugin_id, "path": str(target)}
