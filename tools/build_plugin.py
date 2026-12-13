"""把 ``games/<id>/`` 打成可独立安装的签名插件包。

发布流程::

    python -B tools/build_plugin.py --plugin dotabyss --out local/plugin-packages

输出 ``<id>-<version>.zip``，包内布局与安装目录一致：

- ``plugin.json`` / ``game.json`` 在根；
- ``<id>/`` 是 Python 包，仍按 ``games.<id>`` 加载；
- ``viewer/`` 可选，提供游戏页静态文件；
- ``files.json`` 与 ``files.json.sig`` 是文件哈希清单和 Ed25519 签名。

私钥默认使用 ``local/keys/liovault-build-signing-ed25519.pem``，与程序更新
签名共用。开发调试可用 ``--no-sign``，但安装端默认拒绝无签名包。

正式发布构建加 ``--require-seed``，包内缺 ``<id>/seed/seed.json`` 目录快照时
直接失败，避免打出新装用户看不到总览的包。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import zipfile
from collections.abc import Iterable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.plugins import (
    PLUGIN_FILES_NAME,
    PLUGIN_META_NAME,
    PLUGIN_SIGNATURE_NAME,
    is_link,
    parse_manifest,
)
from core.version import APP_VERSION

#: 发布树根。
PUBLISH_ROOT = Path(__file__).resolve().parents[1]

#: 仓库根。
REPO_ROOT = PUBLISH_ROOT.parent

#: 默认私钥。
DEFAULT_KEY = REPO_ROOT / "local" / "keys" / "liovault-build-signing-ed25519.pem"

#: 默认产物目录。
DEFAULT_OUT = REPO_ROOT / "local" / "plugin-packages"

#: zip 内的固定时间，保证同样输入得到同样字节。
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)

#: 不进入插件包的文件名。
_SKIP_NAMES = frozenset({
    PLUGIN_FILES_NAME,
    PLUGIN_SIGNATURE_NAME,
    "__pycache__",
})

#: 不进入插件包的扩展名。
_SKIP_SUFFIXES = frozenset({".pyc", ".pyo"})


class BuildPluginError(RuntimeError):
    """插件包构建失败。"""


def _read_json(path: Path) -> dict:
    """读取 JSON 对象；失败时抛出构建错误。"""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildPluginError(f"{path} 无法解析: {exc}") from None
    if not isinstance(document, dict):
        raise BuildPluginError(f"{path} 必须是 JSON 对象")
    return document


def _check_module_exists(source: Path, entry: str) -> None:
    """确认入口指向的模块文件存在于插件源包内。

    插件源目录 ``games/<id>/`` 本身对应安装包里的 ``<id>/`` 包，因此
    ``games.<id>.module`` 对应 ``source/module.py``。

    Args:
        source: 插件源目录 ``games/<id>/``。
        entry: 已校验的 ``module:attr`` 入口。

    Raises:
        BuildPluginError: 包目录或模块文件缺失。
    """
    if not (source / "__init__.py").is_file():
        raise BuildPluginError(f"插件源缺 __init__.py: {source}")
    module_name = entry.partition(":")[0]
    parts = module_name.split(".")[2:]
    target = source.joinpath(*parts)
    if target.with_suffix(".py").is_file() or (target / "__init__.py").is_file():
        return
    raise BuildPluginError(f"入口模块不存在: {target}.py")


def _walk_files(root: Path) -> Iterable[tuple[Path, str]]:
    """列出目录下的普通文件，拒绝链接与 Windows junction，跳过缓存。"""
    if not root.is_dir():
        return []
    result: list[tuple[Path, str]] = []
    for path in sorted(root.rglob("*")):
        if is_link(path):
            raise BuildPluginError(f"插件源不能包含链接: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in _SKIP_NAMES for part in relative.parts):
            continue
        if path.suffix.lower() in _SKIP_SUFFIXES:
            continue
        result.append((path, relative.as_posix()))
    return result


def _assets_source(
    publish_root: Path,
    plugin_id: str,
    viewer_root: Path | None,
    assets_root: Path | None,
) -> Path | None:
    """解析插件品牌素材目录；``None`` 表示这个插件没有自带素材。

    Args:
        publish_root: ``LioVault/`` 发布树根。
        plugin_id: 插件 id。
        viewer_root: 游戏页目录（``viewer/app/games/<id>``）。
        assets_root: 显式指定的素材目录。

    Returns:
        Path | None: 素材目录；没有时返回 ``None``。

    Raises:
        BuildPluginError: 显式指定的素材目录不存在。
    """
    if assets_root is not None:
        path = Path(assets_root)
        if not path.is_dir():
            raise BuildPluginError(f"品牌素材目录不存在: {path}")
        return path
    if viewer_root is not None:
        candidate = Path(viewer_root).parent.parent / "assets" / "games" / plugin_id
    else:
        candidate = publish_root / "viewer" / "app" / "assets" / "games" / plugin_id
    return candidate if candidate.is_dir() else None


def _canonical_json(document: dict) -> bytes:
    """生成稳定、紧凑的 JSON 字节。"""
    return json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sign(raw: bytes, private_key) -> str:
    """用 Ed25519 私钥签名并返回 base64 文本。"""
    signature = private_key.sign(raw)
    return base64.b64encode(signature).decode("ascii")


def load_private_key(path: Path):
    """读取 Ed25519 私钥 PEM。"""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError as exc:  # pragma: no cover - 正常安装时可用
        raise BuildPluginError("缺少 cryptography，无法签名插件包") from exc
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise BuildPluginError(f"读不到构建私钥 {path}: {exc}") from exc
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except (ValueError, TypeError) as exc:
        raise BuildPluginError(f"构建私钥无法解析: {exc}") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise BuildPluginError("构建私钥不是 Ed25519")
    return key


def collect_plugin_entries(
    publish_root: Path,
    plugin_id: str,
    *,
    source_root: Path | None = None,
    viewer_root: Path | None = None,
    assets_root: Path | None = None,
) -> tuple[dict, list[tuple[str, bytes]]]:
    """收集插件包内容，返回清单与 ``(包内路径, 字节)`` 列表。

    Args:
        publish_root: ``LioVault/`` 发布树根；未给覆盖路径时按它推导。
        plugin_id: 插件 id，也是包内目录名与 ``games.<id>`` 包名。
        source_root: 插件源目录，本身即包目录（含 ``plugin.json``、
            ``game.json`` 与 ``__init__.py``）；``None`` 时用
            ``publish_root/games/<id>``。
        viewer_root: 游戏页目录（对应包内 ``viewer/app/games/<id>/``）；
            ``None`` 时用 ``publish_root/viewer/app/games/<id>``。
        assets_root: 品牌素材目录（对应包内
            ``viewer/app/assets/games/<id>/``）；``None`` 时从游戏页目录的
            相邻位置自动发现，没有就跳过。

    Returns:
        tuple: ``(plugin.json 文档, 文件列表)``。文件列表不含 ``files.json``
        与签名文件。

    Raises:
        BuildPluginError: 源目录缺失、清单非法、含链接或重复路径。
    """
    publish_root = Path(publish_root)
    source = Path(source_root) if source_root is not None else publish_root / "games" / plugin_id
    if not source.is_dir():
        raise BuildPluginError(f"插件源目录不存在: {source}")
    manifest_path = source / PLUGIN_META_NAME
    manifest = parse_manifest(
        _read_json(manifest_path),
        label=str(manifest_path),
        expected_id=plugin_id,
        app_version=APP_VERSION,
    )
    _check_module_exists(source, manifest.entry)
    if manifest.update is not None:
        _check_module_exists(source, manifest.update)
    output: list[tuple[str, bytes]] = []
    seen: set[str] = set()

    def add(name: str, raw: bytes) -> None:
        if name in seen:
            raise BuildPluginError(f"插件包路径重复: {name}")
        seen.add(name)
        output.append((name, raw))

    game_path = source / manifest.game
    if not game_path.is_file():
        raise BuildPluginError(f"缺少游戏清单: {game_path}")
    add(manifest.game, game_path.read_bytes())

    source_doc = _read_json(manifest_path)
    for path, relative in _walk_files(source):
        if relative in (manifest.game, PLUGIN_META_NAME):
            continue
        add(f"{plugin_id}/{relative}", path.read_bytes())

    viewer_source = (
        Path(viewer_root)
        if viewer_root is not None
        else publish_root / "viewer" / "app" / "games" / plugin_id
    )
    viewer_files = list(_walk_files(viewer_source))
    for path, relative in viewer_files:
        add(f"viewer/app/games/{plugin_id}/{relative}", path.read_bytes())

    asset_source = _assets_source(publish_root, plugin_id, viewer_root, assets_root)
    asset_files = list(_walk_files(asset_source)) if asset_source is not None else []
    for path, relative in asset_files:
        add(f"viewer/app/assets/games/{plugin_id}/{relative}", path.read_bytes())

    source_doc = dict(source_doc)
    if viewer_files or asset_files:
        source_doc["viewer"] = "viewer"
    else:
        source_doc.pop("viewer", None)
    add(PLUGIN_META_NAME, _canonical_json(source_doc))
    return source_doc, output


def build_package(
    plugin_id: str,
    output_dir: Path,
    *,
    publish_root: Path = PUBLISH_ROOT,
    source_root: Path | None = None,
    viewer_root: Path | None = None,
    assets_root: Path | None = None,
    private_key=None,
    require_seed: bool = False,
) -> Path:
    """构建一个插件 zip。

    Args:
        plugin_id: 插件 id。
        output_dir: 产物目录。
        publish_root: 发布树根；未给覆盖路径时按它推导。
        source_root: 插件源目录；``None`` 时用 ``publish_root/games/<id>``。
        viewer_root: 游戏页目录；``None`` 时用
            ``publish_root/viewer/app/games/<id>``。
        assets_root: 品牌素材目录；``None`` 时从游戏页目录的相邻位置
            自动发现。
        private_key: Ed25519 私钥；``None`` 时只打包不签名（开发用）。
        require_seed: 是否要求包内带 ``<id>/seed/seed.json`` 目录快照；
            ``True`` 时缺失即失败，正式发布构建使用。

    Returns:
        Path: 写好的 zip 路径。

    Raises:
        BuildPluginError: 清单非法、路径缺失、缺目录快照或写盘失败。
    """
    manifest_doc, entries = collect_plugin_entries(
        Path(publish_root),
        plugin_id,
        source_root=source_root,
        viewer_root=viewer_root,
        assets_root=assets_root,
    )
    if require_seed:
        seed_entry = f"{plugin_id}/seed/seed.json"
        if not any(name == seed_entry for name, _ in entries):
            raise BuildPluginError(
                f"插件包缺少目录快照 {seed_entry}；请先在插件仓生成 "
                "seed/seed.json 再构建（正式发布必须带目录快照）"
            )
    manifest = parse_manifest(
        manifest_doc,
        label=f"{plugin_id}/{PLUGIN_META_NAME}",
        expected_id=plugin_id,
        app_version=APP_VERSION,
    )
    files_doc = {
        "schema": 1,
        "id": manifest.id,
        "version": manifest.version,
        "files": {
            name: hashlib.sha256(raw).hexdigest()
            for name, raw in entries
        },
    }
    files_raw = _canonical_json(files_doc)
    signature = _sign(files_raw, private_key) if private_key is not None else None

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / f"{manifest.id}-{manifest.version}.zip"
    partial = target.with_name(target.name + ".part")
    try:
        with zipfile.ZipFile(
            partial, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for name, raw in entries:
                info = zipfile.ZipInfo(name, date_time=_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100644 & 0xFFFF) << 16
                if not name.isascii():
                    info.flag_bits |= 0x800
                archive.writestr(info, raw)
            info = zipfile.ZipInfo(PLUGIN_FILES_NAME, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 & 0xFFFF) << 16
            archive.writestr(info, files_raw)
            if signature is not None:
                info = zipfile.ZipInfo(PLUGIN_SIGNATURE_NAME, date_time=_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100644 & 0xFFFF) << 16
                archive.writestr(info, (signature + "\n").encode("ascii"))
        os.replace(partial, target)
    except (OSError, zipfile.BadZipFile) as exc:
        partial.unlink(missing_ok=True)
        raise BuildPluginError(f"写插件包失败: {exc}") from exc
    return target


def _parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="build-plugin")
    parser.add_argument("--plugin", required=True, help="插件 id，对应 games/<id>/")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="产物目录")
    parser.add_argument("--source", type=Path, default=None, help="插件源目录（含 plugin.json）")
    parser.add_argument(
        "--viewer",
        type=Path,
        default=None,
        help="游戏页目录（对应包内 viewer/app/games/<id>/）",
    )
    parser.add_argument(
        "--assets",
        type=Path,
        default=None,
        help="品牌素材目录（对应包内 viewer/app/assets/games/<id>/）；缺省按游戏页目录自动发现",
    )
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY, help="Ed25519 私钥 PEM")
    parser.add_argument("--no-sign", action="store_true", help="只打包，不签名（开发用）")
    parser.add_argument(
        "--require-seed",
        action="store_true",
        help="要求包内带 <id>/seed/seed.json 目录快照（正式发布用）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """构建入口，返回进程退出码。"""
    args = _parser().parse_args(argv)
    try:
        private_key = None
        if not args.no_sign:
            private_key = load_private_key(args.key)
        target = build_package(
            args.plugin,
            args.out,
            source_root=args.source,
            viewer_root=args.viewer,
            assets_root=args.assets,
            private_key=private_key,
            require_seed=args.require_seed,
        )
    except BuildPluginError as exc:
        print(f"构建插件失败: {exc}", file=sys.stderr)
        return 1
    print(target)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
