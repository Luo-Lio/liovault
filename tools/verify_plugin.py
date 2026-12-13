"""校验插件目录或签名插件包是否可安装。

用法::

    python -B tools/verify_plugin.py --package dotabyss-1.0.0.zip
    python -B tools/verify_plugin.py --dir local/plugin-packages/dotabyss
    python -B tools/verify_plugin.py --package dotabyss-1.0.0.zip --require-seed

校验内容与安装端一致：清单字段、``minAppVersion``、签名、逐文件 SHA-256、
文件清单覆盖范围与路径安全。``--allow-unsigned`` 只用于开发期的未签名目录；
发布包必须带签名，正式发布另加 ``--require-seed`` 要求包内带
``<id>/seed/seed.json`` 目录快照。默认不加开关时只在结果里报告 ``seed``。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.plugins import (
    PLUGIN_META_NAME,
    PluginError,
    load_manifest,
    verify_plugin_tree,
)
from core.version import APP_VERSION
from host.plugin_install import (
    PluginInstallError,
    install_plugin_package,
)


def seed_present(root: Path, plugin_id: str) -> bool:
    """检查插件目录是否带目录快照 ``seed/seed.json``。

    打包布局把快照放在 Python 包目录内（包内 ``<id>/seed/seed.json``，
    安装后 ``plugins/<id>/<id>/seed/seed.json``）；源码目录可能直接放在
    插件根（``<id>/seed/seed.json``）。两处都认，与安装端
    ``publish_plugin_seed`` 的候选路径一致。

    Args:
        root: 插件目录；打包根或安装态 ``plugins/<id>/``。
        plugin_id: 插件 id。

    Returns:
        bool: 找到 ``seed.json`` 时为 ``True``。
    """
    candidates = (root / "seed" / "seed.json", root / plugin_id / "seed" / "seed.json")
    return any(path.is_file() for path in candidates)


def _verify_directory(root: Path, *, allow_unsigned: bool) -> dict:
    """校验一个已解压的插件目录。

    Args:
        root: 插件目录。
        allow_unsigned: 没有 ``files.json`` 与签名时是否只检查清单与布局。

    Returns:
        dict: ``{"id", "version", "signature", "viewer", "seed"}``。

    Raises:
        PluginError: 清单或文件树不合法。
    """
    manifest = load_manifest(
        root / PLUGIN_META_NAME,
        expected_id=root.name,
        app_version=APP_VERSION,
    )
    signed = (root / "files.json").is_file() or (root / "files.json.sig").is_file()
    if not signed and not allow_unsigned:
        raise PluginError("缺少 files.json 或 files.json.sig")
    if signed:
        verify_plugin_tree(root, manifest)
    package = root / manifest.id
    if not package.is_dir():
        raise PluginError(f"插件缺 Python 包目录: {package}")
    if not (root / manifest.game).is_file():
        raise PluginError(f"插件缺游戏清单: {root / manifest.game}")
    viewer = manifest.viewer
    if viewer is not None and not (root / viewer).is_dir():
        raise PluginError(f"插件观看层目录不存在: {root / viewer}")
    return {
        "id": manifest.id,
        "version": manifest.version,
        "signature": "signed" if signed else "unsigned",
        "viewer": viewer or "",
        "seed": seed_present(root, manifest.id),
    }


def _verify_package(package: Path) -> dict:
    """校验一个签名插件 zip。

    Args:
        package: 插件包路径。

    Returns:
        dict: ``{"id", "version", "path", "replaced", "signature", "seed"}``；
        ``path`` 指向传入的插件包，不暴露校验用的临时目录。

    Raises:
        PluginInstallError: 包不合法或签名/哈希校验失败。
    """
    with tempfile.TemporaryDirectory(prefix="liovault-verify-") as tmp:
        plugins_root = Path(tmp) / "plugins"
        result = install_plugin_package(
            package,
            plugins_root,
            force=True,
            app_version=APP_VERSION,
        )
        result["signature"] = "signed"
        result["path"] = str(package)
        result["seed"] = seed_present(plugins_root / result["id"], result["id"])
        return result


def _parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="verify-plugin")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--package", type=Path, help="插件 zip 路径")
    target.add_argument("--dir", type=Path, help="已解压的插件目录")
    parser.add_argument(
        "--allow-unsigned",
        action="store_true",
        help="允许未签名目录（仅开发用）",
    )
    parser.add_argument(
        "--require-seed",
        action="store_true",
        help="要求插件带目录快照 seed/seed.json（正式发布用）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """校验入口，返回进程退出码。"""
    args = _parser().parse_args(argv)
    try:
        if args.package is not None:
            if not args.package.is_file():
                raise PluginInstallError(f"插件包不存在: {args.package}")
            if not zipfile.is_zipfile(args.package):
                raise PluginInstallError(f"不是有效的 zip: {args.package}")
            result = _verify_package(args.package)
        else:
            if not args.dir.is_dir():
                raise PluginError(f"插件目录不存在: {args.dir}")
            result = _verify_directory(args.dir, allow_unsigned=args.allow_unsigned)
        if args.require_seed and not result["seed"]:
            raise PluginError(
                f"插件缺目录快照 {result['id']}/seed/seed.json；"
                "正式发布包必须带目录快照"
            )
    except (PluginError, PluginInstallError) as exc:
        print(f"插件校验失败: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
