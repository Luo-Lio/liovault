"""插件清单、签名校验与版本选择。"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import games
from core.plugins import (
    PLUGIN_FILES_NAME,
    PLUGIN_META_NAME,
    PLUGIN_SIGNATURE_NAME,
    PluginError,
    PluginManager,
    parse_manifest,
    verify_plugin_tree,
)


def _key_pair() -> tuple[Ed25519PrivateKey, bytes]:
    """生成测试用 Ed25519 密钥对。"""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return private, public


def _plugin_doc(version: str = "1.0.0", *, plugin_id: str = "demo") -> dict:
    """构造最小插件清单。"""
    return {
        "schema": 1,
        "id": plugin_id,
        "name": "演示",
        "version": version,
        "apiVersion": 1,
        "minAppVersion": "0.0.1",
        "entry": f"games.{plugin_id}.module:MODULE",
        "game": "game.json",
    }


def _write_installed_plugin(
    root: Path,
    *,
    version: str = "2.0.0",
    private: Ed25519PrivateKey | None = None,
    plugin_id: str = "demo",
    marker: str = "installed",
) -> Path:
    """写一个带签名与观看层的安装态插件。"""
    plugin_root = root / plugin_id
    package = plugin_root / plugin_id
    package.mkdir(parents=True)
    plugin_doc = _plugin_doc(version, plugin_id=plugin_id)
    plugin_doc["viewer"] = "viewer"
    plugin_root.joinpath(PLUGIN_META_NAME).write_text(
        json.dumps(plugin_doc, ensure_ascii=False),
        encoding="utf-8",
    )
    plugin_root.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": plugin_id, "name": "演示"}, ensure_ascii=False),
        encoding="utf-8",
    )
    package.joinpath("__init__.py").write_text("", encoding="utf-8")
    package.joinpath("module.py").write_text(
        f"MODULE = {marker!r}\n",
        encoding="utf-8",
    )
    viewer = plugin_root / "viewer" / "app" / "games" / plugin_id
    viewer.mkdir(parents=True)
    viewer.joinpath("index.html").write_text("demo", encoding="utf-8")

    files: dict[str, str] = {}
    for path in sorted(plugin_root.rglob("*")):
        if not path.is_file() or path.name in (PLUGIN_FILES_NAME, PLUGIN_SIGNATURE_NAME):
            continue
        files[path.relative_to(plugin_root).as_posix()] = hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
    raw = json.dumps(
        {"schema": 1, "id": plugin_id, "version": version, "files": files},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    plugin_root.joinpath(PLUGIN_FILES_NAME).write_bytes(raw)
    assert private is not None
    plugin_root.joinpath(PLUGIN_SIGNATURE_NAME).write_text(
        base64.b64encode(private.sign(raw)).decode("ascii"),
        encoding="ascii",
    )
    return plugin_root


def _write_dev_plugin(
    root: Path,
    *,
    plugin_id: str = "demo",
    version: str = "1.0.0",
    viewer: bool = True,
) -> Path:
    """写一个未打包的插件源码仓。"""
    source = root / plugin_id
    source.mkdir(parents=True)
    document = _plugin_doc(version, plugin_id=plugin_id)
    if viewer:
        document["viewer"] = "viewer"
    source.joinpath(PLUGIN_META_NAME).write_text(
        json.dumps(document, ensure_ascii=False),
        encoding="utf-8",
    )
    source.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": plugin_id, "name": "开发"}, ensure_ascii=False),
        encoding="utf-8",
    )
    source.joinpath("__init__.py").write_text("", encoding="utf-8")
    source.joinpath("module.py").write_text("MODULE = 'dev'\n", encoding="utf-8")
    if viewer:
        viewer_dir = root / "viewer" / "app" / "games" / plugin_id
        viewer_dir.mkdir(parents=True)
        viewer_dir.joinpath("index.html").write_text("dev", encoding="utf-8")
    return source


def test_repository_games_all_declare_plugin_manifests():
    """现有三款游戏都带插件清单，入口与索引声明一致。"""
    publish_root = Path(__file__).resolve().parents[2]
    games_root = publish_root / "games"
    index = json.loads((games_root / "index.json").read_text(encoding="utf-8"))
    expected = {item["id"]: item for item in index["games"]}

    manager = PluginManager(games_root)
    try:
        assert manager.errors == []
        assert manager.ids() == set(expected)
        for plugin_id, item in expected.items():
            plugin = manager.get(plugin_id)
            assert plugin is not None
            assert plugin.bundled is True
            assert plugin.manifest.entry == item["entry"]
            assert plugin.manifest.update == item.get("update")
            assert plugin.game_meta == games_root / plugin_id / "game.json"
    finally:
        manager.close()


def test_parse_manifest_rejects_mismatched_id_and_entry():
    """清单 id 必须与目录一致，入口只能指向本插件包。"""
    with pytest.raises(PluginError, match="不一致"):
        parse_manifest(_plugin_doc(), expected_id="other")
    document = _plugin_doc()
    document["entry"] = "games.other.module:MODULE"
    with pytest.raises(PluginError, match="必须指向"):
        parse_manifest(document)
    document = _plugin_doc()
    document["apiVersion"] = 99
    with pytest.raises(PluginError, match="apiVersion"):
        parse_manifest(document)
    document = _plugin_doc()
    document["game"] = "C:/game.json"
    with pytest.raises(PluginError, match="冒号"):
        parse_manifest(document)


def test_parse_manifest_rejects_min_app_version():
    """最低主程序版本高于当前版本时拒绝加载。"""
    document = _plugin_doc()
    document["minAppVersion"] = "99.0.0"
    with pytest.raises(PluginError, match="需要主程序"):
        parse_manifest(document)


def test_installed_plugin_overrides_bundled_and_exposes_viewer(tmp_path):
    """同 id 的已安装插件版本更高时覆盖内置插件。"""
    private, public = _key_pair()
    games_root = tmp_path / "games"
    bundled = games_root / "demo"
    (bundled / "demo").mkdir(parents=True)
    bundled.joinpath(PLUGIN_META_NAME).write_text(
        json.dumps(_plugin_doc("1.0.0"), ensure_ascii=False),
        encoding="utf-8",
    )
    bundled.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": "demo", "name": "内置"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (bundled / "demo" / "__init__.py").write_text("", encoding="utf-8")
    (bundled / "demo" / "module.py").write_text("MODULE = 'bundled'\n", encoding="utf-8")

    installed_root = tmp_path / "plugins"
    _write_installed_plugin(installed_root, private=private)

    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        public_key=public,
        require_signature=True,
    )
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.version == "2.0.0"
        assert plugin.bundled is False
        assert plugin.viewer_root is not None
        assert str((installed_root / "demo").resolve()) in games.__path__
    finally:
        manager.close()


def test_dev_plugin_loads_unsigned_overrides_installed_and_exposes_viewer(tmp_path):
    """开发目录中的插件不需要签名，并优先于同 id 的已安装版本。"""
    private, public = _key_pair()
    games_root = tmp_path / "games"
    games_root.mkdir()
    installed_root = tmp_path / "plugins"
    _write_installed_plugin(installed_root, private=private, version="9.0.0")
    dev_root = tmp_path / "plugin-repo"
    source = _write_dev_plugin(dev_root, version="1.0.0", viewer=True)

    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        dev_roots=[dev_root],
        public_key=public,
    )
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.dev is True
        assert plugin.bundled is False
        assert plugin.verified is False
        assert plugin.version == "1.0.0"
        assert plugin.root == source
        assert plugin.viewer_root == dev_root / "viewer"
        assert games.__path__[0] == str(dev_root.resolve())
    finally:
        manager.close()
    assert str(dev_root.resolve()) not in games.__path__


def test_dev_plugin_without_viewer_uses_main_viewer_fallback(tmp_path):
    """没有 viewer/ 的开发插件回落到主程序观看层。"""
    games_root = tmp_path / "games"
    games_root.mkdir()
    dev_root = tmp_path / "plugin-repo"
    _write_dev_plugin(dev_root, viewer=False)

    manager = PluginManager(games_root, dev_roots=[dev_root])
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.viewer_root is None
    finally:
        manager.close()


def test_dev_plugin_rejects_broken_manifest_and_missing_package(tmp_path):
    """开发目录同样校验清单、包目录与入口。"""
    games_root = tmp_path / "games"
    games_root.mkdir()
    dev_root = tmp_path / "plugin-repo"
    source = _write_dev_plugin(dev_root)
    source.joinpath(PLUGIN_META_NAME).write_text("{}", encoding="utf-8")

    manager = PluginManager(games_root, dev_roots=[dev_root])
    try:
        assert manager.get("demo") is None
        assert any("schema" in error for error in manager.errors)
    finally:
        manager.close()

    source = _write_dev_plugin(tmp_path / "no-init")
    source.joinpath("__init__.py").unlink()
    manager = PluginManager(games_root, dev_roots=[tmp_path / "no-init"])
    try:
        assert manager.get("demo") is None
        assert any("__init__.py" in error for error in manager.errors)
    finally:
        manager.close()


def test_dev_plugin_duplicate_id_uses_last_root_and_reports(tmp_path):
    """同一 id 出现在多个开发目录时以最后一个为准，并留下诊断。"""
    games_root = tmp_path / "games"
    games_root.mkdir()
    first = tmp_path / "first"
    second = tmp_path / "second"
    _write_dev_plugin(first, version="1.0.0")
    _write_dev_plugin(second, version="2.0.0")

    manager = PluginManager(games_root, dev_roots=[first, second])
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.version == "2.0.0"
        assert any("多个 --plugin-dir" in error for error in manager.errors)
    finally:
        manager.close()


def test_missing_dev_plugin_root_is_reported(tmp_path):
    """不存在的开发目录不阻止启动，只记录诊断。"""
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, dev_roots=[tmp_path / "missing"])
    try:
        assert manager.plugins() == []
        assert any("不存在" in error for error in manager.errors)
    finally:
        manager.close()


def test_tampered_installed_plugin_is_not_loaded(tmp_path):
    """安装态文件被改动后验签/哈希失败，回退到内置版本并记录错误。"""
    private, public = _key_pair()
    games_root = tmp_path / "games"
    bundled = games_root / "demo"
    (bundled / "demo").mkdir(parents=True)
    bundled.joinpath(PLUGIN_META_NAME).write_text(
        json.dumps(_plugin_doc("1.0.0"), ensure_ascii=False),
        encoding="utf-8",
    )
    bundled.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": "demo", "name": "内置"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (bundled / "demo" / "__init__.py").write_text("", encoding="utf-8")
    (bundled / "demo" / "module.py").write_text("MODULE = 'bundled'\n", encoding="utf-8")

    installed_root = tmp_path / "plugins"
    plugin_root = _write_installed_plugin(installed_root, private=private)
    (plugin_root / "demo" / "module.py").write_text("MODULE = 'tampered'\n", encoding="utf-8")

    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        public_key=public,
        require_signature=True,
    )
    try:
        assert manager.get("demo").bundled is True
        assert any("哈希不符" in error for error in manager.errors)
    finally:
        manager.close()


def test_refresh_ignores_hidden_install_staging_directories(tmp_path):
    """下载或安装中的点开头暂存目录不能进入插件发现结果。"""
    games_root = tmp_path / "games"
    games_root.mkdir()
    installed_root = tmp_path / "plugins"
    staging = installed_root / ".install-test"
    staging.mkdir(parents=True)
    (staging / PLUGIN_META_NAME).write_text(
        json.dumps(_plugin_doc("2.0.0"), ensure_ascii=False),
        encoding="utf-8",
    )

    manager = PluginManager(games_root, installed_root=installed_root)
    try:
        assert manager.plugins() == []
        assert manager.errors == []
    finally:
        manager.close()


def test_refresh_removes_stale_installed_path(tmp_path):
    """已安装插件被移除后，刷新退回内置版本并撤销路径。"""
    private, public = _key_pair()
    games_root = tmp_path / "games"
    bundled = games_root / "demo"
    (bundled / "demo").mkdir(parents=True)
    bundled.joinpath(PLUGIN_META_NAME).write_text(
        json.dumps(_plugin_doc("1.0.0"), ensure_ascii=False),
        encoding="utf-8",
    )
    bundled.joinpath("game.json").write_text(
        json.dumps({"schema": 1, "id": "demo", "name": "内置"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (bundled / "demo" / "__init__.py").write_text("", encoding="utf-8")
    (bundled / "demo" / "module.py").write_text("MODULE = 'bundled'\n", encoding="utf-8")

    installed_root = tmp_path / "plugins"
    plugin_root = _write_installed_plugin(installed_root, private=private)
    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        public_key=public,
        require_signature=True,
    )
    installed_path = str(plugin_root.resolve())
    try:
        assert manager.get("demo").bundled is False
        assert installed_path in games.__path__
        shutil.rmtree(plugin_root)
        manager.refresh()
        assert manager.get("demo").bundled is True
        assert installed_path not in games.__path__
    finally:
        manager.close()


def test_refresh_purges_changed_game_modules(tmp_path):
    """插件来源变化后，下一次导入必须重新解析 ``games.<id>``。"""
    private, public = _key_pair()
    games_root = tmp_path / "games"
    games_root.mkdir()
    dev_root = tmp_path / "dev"
    dev_root.mkdir()
    installed_root = tmp_path / "plugins"
    plugin_root = _write_installed_plugin(installed_root, private=private)
    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        dev_roots=[dev_root],
        public_key=public,
        require_signature=True,
    )
    try:
        imported = importlib.import_module("games.demo.module")
        assert imported.MODULE == "installed"
        shutil.rmtree(plugin_root)
        _write_dev_plugin(dev_root, version="3.0.0")
        manager.refresh()
        assert manager.get("demo").dev is True
        assert "games.demo.module" not in sys.modules
        reloaded = importlib.import_module("games.demo.module")
        assert reloaded.MODULE == "dev"
    finally:
        manager.close()
        for name in list(sys.modules):
            if name == "games.demo" or name.startswith("games.demo."):
                sys.modules.pop(name, None)
        if getattr(games, "demo", None) is not None:
            delattr(games, "demo")


def test_verify_plugin_tree_rejects_unlisted_file(tmp_path):
    """文件树含未声明文件时拒绝加载。"""
    private, public = _key_pair()
    root = tmp_path / "plugins"
    plugin_root = _write_installed_plugin(root, private=private)
    plugin_root.joinpath("extra.py").write_text("x = 1\n", encoding="utf-8")
    manifest = parse_manifest(
        json.loads(plugin_root.joinpath(PLUGIN_META_NAME).read_text(encoding="utf-8"))
    )
    with pytest.raises(PluginError, match="未声明文件"):
        verify_plugin_tree(plugin_root, manifest, public_key=public)
