"""插件包构建与安装。"""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import host.plugin_install as plugin_install_module
from core.plugins import PluginManager, is_link
from host.plugin_install import (
    PluginInstallError,
    install_plugin_package,
    remove_plugin,
)
from tools import build_plugin


def _key(tmp_path: Path) -> tuple[Ed25519PrivateKey, bytes, Path]:
    """生成私钥、公钥原始字节与 PEM 文件路径。"""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = tmp_path / "key.pem"
    path.write_bytes(pem)
    return private, public, path


def _source_plugin(tmp_path: Path, version: str = "1.0.0") -> Path:
    """写一个可构建的插件源树。"""
    publish = tmp_path / "LioVault"
    source = publish / "games" / "demo"
    package = source
    package.mkdir(parents=True)
    source.joinpath("plugin.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "id": "demo",
                "name": "演示",
                "version": version,
                "apiVersion": 1,
                "minAppVersion": "0.0.1",
                "entry": "games.demo.module:MODULE",
                "game": "game.json",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    source.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": "demo", "name": "演示"}, ensure_ascii=False),
        encoding="utf-8",
    )
    source.joinpath("__init__.py").write_text("", encoding="utf-8")
    source.joinpath("module.py").write_text("MODULE = 'source'\n", encoding="utf-8")
    viewer = publish / "viewer" / "app" / "games" / "demo"
    viewer.mkdir(parents=True)
    viewer.joinpath("index.html").write_text("demo page", encoding="utf-8")
    return publish


def test_build_and_install_signed_plugin(tmp_path):
    """构建带签名的插件包，安装后加载器选中安装版本。"""
    private, public, _key_path = _key(tmp_path)
    publish = _source_plugin(tmp_path)
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    plugins_root = tmp_path / "plugins"
    result = install_plugin_package(package, plugins_root, public_key=public)
    assert result["id"] == "demo"
    assert result["version"] == "1.0.0"
    target = plugins_root / "demo"
    assert (target / "demo" / "module.py").is_file()
    assert (target / "viewer" / "app" / "games" / "demo" / "index.html").is_file()

    manager = PluginManager(
        tmp_path / "games",
        installed_root=plugins_root,
        public_key=public,
    )
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.version == "1.0.0"
        assert plugin.bundled is False
        assert plugin.viewer_root == target / "viewer"
    finally:
        manager.close()


def test_install_rejects_unsigned_package(tmp_path):
    """未签名包不能安装。"""
    publish = _source_plugin(tmp_path)
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
    )
    with pytest.raises(PluginInstallError, match="缺少插件签名"):
        install_plugin_package(package, tmp_path / "plugins")


def test_install_rejects_tampered_package(tmp_path):
    """改过包内文件但签名与哈希未同步时拒绝安装。"""
    private, public, _key_path = _key(tmp_path)
    publish = _source_plugin(tmp_path)
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(package) as source, zipfile.ZipFile(tampered, "w") as target:
        for info in source.infolist():
            raw = source.read(info.filename)
            if info.filename == "demo/module.py":
                raw = b"MODULE = 'tampered'\n"
            target.writestr(info, raw)
    with pytest.raises(PluginInstallError, match="哈希不符"):
        install_plugin_package(tampered, tmp_path / "plugins", public_key=public)


def test_install_rejects_zip_slip(tmp_path):
    """包内路径越界时直接拒绝。"""
    package = tmp_path / "bad.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("../evil.txt", "x")
    with pytest.raises(PluginInstallError, match="非法路径"):
        install_plugin_package(package, tmp_path / "plugins")


def test_install_requires_force_for_same_or_lower_version(tmp_path):
    """同版本重装与降级都需要 --force。"""
    private, public, _key_path = _key(tmp_path)
    publish = _source_plugin(tmp_path, "2.0.0")
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    plugins_root = tmp_path / "plugins"
    install_plugin_package(package, plugins_root, public_key=public)
    with pytest.raises(PluginInstallError, match="已安装"):
        install_plugin_package(package, plugins_root, public_key=public)
    assert install_plugin_package(
        package, plugins_root, public_key=public, force=True
    )["version"] == "2.0.0"

    publish2 = _source_plugin(tmp_path / "old", "1.0.0")
    old_package = build_plugin.build_package(
        "demo",
        tmp_path / "out2",
        publish_root=publish2,
        private_key=private,
    )
    with pytest.raises(PluginInstallError, match="低于"):
        install_plugin_package(old_package, plugins_root, public_key=public)


def test_remove_plugin(tmp_path):
    """移除已安装插件，保留可写目录。"""
    private, public, _key_path = _key(tmp_path)
    publish = _source_plugin(tmp_path)
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    plugins_root = tmp_path / "plugins"
    install_plugin_package(package, plugins_root, public_key=public)
    assert remove_plugin("demo", plugins_root)["id"] == "demo"
    assert not (plugins_root / "demo").exists()
    with pytest.raises(PluginInstallError, match="未安装"):
        remove_plugin("demo", plugins_root)


def test_remove_plugin_rejects_path_ids(tmp_path):
    """移除接口只接受插件 id，不能拿 ``.`` 或路径当目录。"""
    plugins_root = tmp_path / "plugins"
    plugins_root.mkdir()
    for value in (".", "..", "a/b", "a\\b", "Demo", ""):
        with pytest.raises(PluginInstallError, match="id 非法"):
            remove_plugin(value, plugins_root)
    assert plugins_root.is_dir()


def test_linked_plugin_directory_is_refused(tmp_path, monkeypatch):
    """目标目录是链接时既不覆盖也不删除，原内容保持不动。"""
    private, public, _key_path = _key(tmp_path)
    publish = _source_plugin(tmp_path)
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    plugins_root = tmp_path / "plugins"
    target = plugins_root / "demo"
    target.mkdir(parents=True)
    marker = target / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(
        plugin_install_module,
        "is_link",
        lambda path: Path(path) == target,
    )
    with pytest.raises(PluginInstallError, match="链接"):
        install_plugin_package(package, plugins_root, public_key=public)
    assert marker.read_text(encoding="utf-8") == "keep"
    with pytest.raises(PluginInstallError, match="链接"):
        remove_plugin("demo", plugins_root)
    assert marker.read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(os.name != "nt", reason="junction 只在 Windows 上创建")
def test_is_link_detects_windows_junction(tmp_path):
    """Windows junction 也是链接，扫描与移除都不能把它当普通目录。"""
    real = tmp_path / "real"
    real.mkdir()
    junction = tmp_path / "junction"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(real)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"无法创建 junction: {result.stderr or result.stdout}")
    assert is_link(junction)
    assert junction.is_dir()
