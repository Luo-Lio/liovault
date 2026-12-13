"""插件模板、构建与校验工具。"""

from __future__ import annotations

import base64
import hashlib
import json
import zipfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.plugins import PluginError, PluginManager, parse_manifest
from core.version import APP_VERSION
from host.plugin_install import install_plugin_package
from tools import build_plugin, build_plugin_index, new_game_plugin, verify_plugin


def _key_pair() -> tuple[Ed25519PrivateKey, bytes]:
    """生成测试用 Ed25519 密钥对。"""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return private, public


def _use_public_key(monkeypatch, public: bytes) -> None:
    """把官方公钥临时替换成测试公钥。"""
    encoded = base64.b64encode(public).decode("ascii")
    monkeypatch.setattr("core.identity.PUBLIC_KEY", encoded)
    monkeypatch.setattr("core.identity.PLUGIN_PUBLIC_KEY", encoded)


def _index_archive(path, plugin_id, version, *, name=None):
    document = {
        "schema": 1,
        "id": plugin_id,
        "name": name or plugin_id.upper(),
        "version": version,
        "apiVersion": 1,
        "minAppVersion": "0.7.21",
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("plugin.json", json.dumps(document, ensure_ascii=False))
        archive.writestr("payload.txt", f"{plugin_id} {version}")
    return path


def test_build_plugin_index_keeps_all_versions_and_emits_asset_metadata(tmp_path):
    archives = tmp_path / "archives"
    archives.mkdir()
    old = _index_archive(archives / "demo-1.0.0.zip", "demo", "1.0.0")
    latest = _index_archive(archives / "demo 1.2.0.zip", "demo", "1.2.0", name="演示")
    other = _index_archive(archives / "other-2.0.0.zip", "other", "2.0.0")
    output = tmp_path / "release" / "plugins.json"

    result = build_plugin_index.build_plugin_index(
        archives,
        "https://example.test/release/",
        output,
    )

    document = json.loads(result.read_text(encoding="utf-8"))
    assert result == output
    assert document["schema"] == 1
    assert document["keyId"]
    assert document["generatedAt"].endswith("Z")
    assert [plugin["id"] for plugin in document["plugins"]] == ["demo", "other"]
    demo = document["plugins"][0]
    assert demo["status"] == "released"
    assert demo["version"] == "1.2.0"
    assert demo["name"] == "演示"
    assert demo["url"] == "https://example.test/release/demo%201.2.0.zip"
    assert demo["sha256"] == hashlib.sha256(latest.read_bytes()).hexdigest()
    assert demo["size"] == latest.stat().st_size
    assert [item["version"] for item in demo["versions"]] == ["1.2.0", "1.0.0"]
    assert demo["versions"][1]["url"] == "https://example.test/release/demo-1.0.0.zip"
    assert demo["versions"][1]["sha256"] == hashlib.sha256(old.read_bytes()).hexdigest()
    assert old.is_file() and other.is_file()


def test_build_plugin_index_reads_default_release_status_file(tmp_path):
    _index_archive(tmp_path / "demo.zip", "demo", "1.0.0")
    _index_archive(tmp_path / "other.zip", "other", "1.0.0")
    (tmp_path / "release-status.json").write_text(
        json.dumps({
            "demo": {"status": "paused", "note": "等待验收"},
            "other": {
                "status": "paused",
                "text": "待发布",
                "note": "正式发布前不可下载安装。",
            },
        }),
        encoding="utf-8",
    )

    result = build_plugin_index.build_plugin_index(
        tmp_path,
        "https://example.test/release",
    )
    records = {
        item["id"]: item
        for item in json.loads(result.read_text(encoding="utf-8"))["plugins"]
    }

    assert records["demo"]["status"] == "paused"
    assert records["demo"]["statusNote"] == "等待验收"
    assert records["other"]["status"] == "paused"
    assert records["other"]["statusText"] == "待发布"
    assert records["other"]["statusNote"] == "正式发布前不可下载安装。"


@pytest.mark.parametrize(
    "status_document,match",
    [
        ({"missing": {"status": "paused"}}, "未选中的插件 id"),
        ({"demo": {"status": "pending"}}, "status 只能是 released 或 paused"),
        ({"demo": {"status": []}}, "status 只能是 released 或 paused"),
        ({"demo": {"status": "paused", "text": "  "}}, "text 必须是非空字符串"),
        ({"demo": {"status": "paused", "text": 1}}, "text 必须是非空字符串"),
        ({"demo": {"status": "paused", "note": "  "}}, "note 必须是非空字符串"),
        ({"demo": {"status": "paused", "note": 1}}, "note 必须是非空字符串"),
    ],
)
def test_build_plugin_index_rejects_invalid_release_status(
    tmp_path,
    status_document,
    match,
):
    _index_archive(tmp_path / "demo.zip", "demo", "1.0.0")
    (tmp_path / "release-status.json").write_text(
        json.dumps(status_document),
        encoding="utf-8",
    )

    with pytest.raises(build_plugin_index.BuildPluginIndexError, match=match):
        build_plugin_index.build_plugin_index(tmp_path, "https://example.test/release")


def test_build_plugin_index_rejects_duplicate_id_and_version(tmp_path):
    _index_archive(tmp_path / "one.zip", "demo", "1.0.0")
    _index_archive(tmp_path / "two.zip", "demo", "1.0.0")
    with pytest.raises(build_plugin_index.BuildPluginIndexError, match="重复版本"):
        build_plugin_index.build_plugin_index(tmp_path, "https://example.test/release")


def test_build_plugin_index_marks_canary_and_yanked_versions(tmp_path):
    _index_archive(tmp_path / "demo-1.0.0.zip", "demo", "1.0.0")
    _index_archive(tmp_path / "demo-1.1.0.zip", "demo", "1.1.0")
    _index_archive(tmp_path / "demo-1.2.0.zip", "demo", "1.2.0")
    (tmp_path / "release-status.json").write_text(
        json.dumps(
            {
                "demo": {
                    "status": "released",
                    "versions": {
                        "1.1.0": {"channel": "canary", "note": "内测"},
                        "1.2.0": {"yanked": True, "note": "启动崩溃"},
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    result = build_plugin_index.build_plugin_index(
        tmp_path,
        "https://example.test/release",
    )
    demo = json.loads(result.read_text(encoding="utf-8"))["plugins"][0]

    assert demo["version"] == "1.0.0"
    assert [item["version"] for item in demo["versions"]] == ["1.2.0", "1.1.0", "1.0.0"]
    assert demo["versions"][0]["yanked"] is True
    assert demo["versions"][0]["yankedReason"] == "启动崩溃"
    assert demo["versions"][1]["channel"] == "canary"
    assert "channel" not in demo["versions"][2]
    assert "yanked" not in demo["versions"][2]


def test_build_plugin_index_rejects_index_without_stable_version(tmp_path):
    _index_archive(tmp_path / "demo-1.0.0.zip", "demo", "1.0.0")
    (tmp_path / "release-status.json").write_text(
        json.dumps({"demo": {"status": "released", "versions": {"1.0.0": {"yanked": True}}}}),
        encoding="utf-8",
    )

    with pytest.raises(build_plugin_index.BuildPluginIndexError, match="没有可推荐的稳定版本"):
        build_plugin_index.build_plugin_index(tmp_path, "https://example.test/release")


@pytest.mark.parametrize(
    "version_meta,match",
    [
        ({"1.0.0": {"channel": "beta"}}, "channel 只能是 stable 或 canary"),
        ({"1.0.0": {"yanked": "yes"}}, "yanked 必须是布尔值"),
        ({"1.0.0": {"note": "  "}}, "note 必须是非空字符串"),
        ({"1.0.0": {"unknown": True}}, "含未知字段"),
        ({"2.0.0": {"channel": "stable"}}, "未选中的版本"),
    ],
)
def test_build_plugin_index_rejects_invalid_version_metadata(tmp_path, version_meta, match):
    _index_archive(tmp_path / "demo.zip", "demo", "1.0.0")
    (tmp_path / "release-status.json").write_text(
        json.dumps({"demo": {"status": "released", "versions": version_meta}}),
        encoding="utf-8",
    )

    with pytest.raises(build_plugin_index.BuildPluginIndexError, match=match):
        build_plugin_index.build_plugin_index(tmp_path, "https://example.test/release")


def test_new_game_plugin_creates_flat_source_tree(tmp_path):
    """模板在 games/<id>/ 下直接生成 Python 包，并生成观看层页面。"""
    root = tmp_path / "LioVault"
    written = new_game_plugin.create_plugin(
        root,
        "demo",
        "演示游戏",
        min_app_version=APP_VERSION,
    )
    assert (root / "games" / "demo" / "__init__.py").is_file()
    assert (root / "games" / "demo" / "module.py").is_file()
    assert (root / "viewer" / "app" / "games" / "demo" / "index.html").is_file()
    assert len(written) == 7

    manifest = parse_manifest(
        json.loads((root / "games" / "demo" / "plugin.json").read_text(encoding="utf-8")),
        expected_id="demo",
    )
    assert manifest.name == "演示游戏"
    assert manifest.entry == "games.demo.module:MODULE"
    assert manifest.viewer is None


def test_new_game_plugin_refuses_existing_directory(tmp_path):
    """目标目录已存在时不覆盖。"""
    root = tmp_path / "LioVault"
    new_game_plugin.create_plugin(root, "demo", "演示游戏", min_app_version="0.0.1")
    with pytest.raises(new_game_plugin.NewPluginError, match="不覆盖"):
        new_game_plugin.create_plugin(root, "demo", "另一个名字", min_app_version="0.0.1")


def test_generated_plugin_builds_and_installs(tmp_path, monkeypatch):
    """模板生成的源目录可以签名打包，并按安装态布局加载。"""
    private, public = _key_pair()
    _use_public_key(monkeypatch, public)
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    (publish / "games" / "index.json").write_text(
        '{"schema":1,"games":[]}',
        encoding="utf-8",
    )
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    assert package.is_file()

    plugins_root = tmp_path / "plugins"
    install_plugin_package(package, plugins_root, public_key=public)
    manager = PluginManager(
        publish / "games",
        installed_root=plugins_root,
        public_key=public,
    )
    try:
        plugin = manager.get("demo")
        assert plugin is not None
        assert plugin.bundled is False
        assert plugin.version == "0.1.0"
        assert plugin.viewer_root is not None
        assert (plugins_root / "demo" / "demo" / "module.py").is_file()
        assert manager.errors == []
    finally:
        manager.close()


def test_build_plugin_includes_brand_assets_from_sibling_directory(tmp_path):
    """插件包同时收录游戏页与相邻的品牌素材目录。"""
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    assets = publish / "viewer" / "app" / "assets" / "games" / "demo"
    assets.mkdir(parents=True)
    icon = assets / "icon.png"
    icon.write_bytes(b"\x89PNG\r\n\x1a\nbrand")

    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
    )
    with zipfile.ZipFile(package) as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("plugin.json"))
        assert archive.read("viewer/app/assets/games/demo/icon.png") == icon.read_bytes()
    assert "viewer/app/games/demo/index.html" in names
    assert "viewer/app/assets/games/demo/icon.png" in names
    assert manifest["viewer"] == "viewer"


def test_build_plugin_rejects_missing_entry_module(tmp_path):
    """入口模块不存在时构建失败，不产出不可加载的包。"""
    publish = tmp_path / "LioVault"
    source = publish / "games" / "demo"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "plugin.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "id": "demo",
                "name": "演示",
                "version": "1.0.0",
                "apiVersion": 1,
                "minAppVersion": "0.0.1",
                "entry": "games.demo.module:MODULE",
            }
        ),
        encoding="utf-8",
    )
    (source / "game.json").write_text('{"schema":1,"id":"demo","name":"演示"}', encoding="utf-8")
    with pytest.raises(build_plugin.BuildPluginError, match="入口模块不存在"):
        build_plugin.build_package("demo", tmp_path / "out", publish_root=publish)


def test_build_plugin_require_seed_rejects_missing_seed(tmp_path):
    """正式发布构建要求目录快照，源目录没有 seed 时失败。"""
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    with pytest.raises(build_plugin.BuildPluginError, match=r"seed/seed\.json"):
        build_plugin.build_package(
            "demo",
            tmp_path / "out",
            publish_root=publish,
            require_seed=True,
        )


def test_build_plugin_require_seed_includes_seed_snapshot(tmp_path):
    """源目录补上 seed/seed.json 后，包内出现 <id>/seed/seed.json。"""
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    seed = publish / "games" / "demo" / "seed"
    seed.mkdir(parents=True)
    (seed / "seed.json").write_text('{"schema":1}', encoding="utf-8")

    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        require_seed=True,
    )
    with zipfile.ZipFile(package) as archive:
        assert "demo/seed/seed.json" in archive.namelist()


def test_seed_present_recognises_plugin_layouts(tmp_path):
    """目录快照放在插件根或 Python 包目录内都算有。"""
    root = tmp_path / "plugins" / "demo"
    root.mkdir(parents=True)

    assert verify_plugin.seed_present(root, "demo") is False

    source_seed = root / "seed"
    source_seed.mkdir()
    (source_seed / "seed.json").write_text('{"schema":1}', encoding="utf-8")
    assert verify_plugin.seed_present(root, "demo") is True

    (source_seed / "seed.json").unlink()
    package_seed = root / "demo" / "seed"
    package_seed.mkdir(parents=True)
    (package_seed / "seed.json").write_text('{"schema":1}', encoding="utf-8")
    assert verify_plugin.seed_present(root, "demo") is True


def test_verify_plugin_accepts_signed_package_and_directory(tmp_path, monkeypatch):
    """校验工具对签名包与安装目录给出一致结论。"""
    private, public = _key_pair()
    _use_public_key(monkeypatch, public)
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    package = build_plugin.build_package(
        "demo",
        tmp_path / "out",
        publish_root=publish,
        private_key=private,
    )
    plugins_root = tmp_path / "plugins"
    install_plugin_package(package, plugins_root, public_key=public)

    package_result = verify_plugin._verify_package(package)
    assert package_result["signature"] == "signed"
    assert package_result["path"] == str(package)
    assert package_result["seed"] is False
    result = verify_plugin._verify_directory(plugins_root / "demo", allow_unsigned=False)
    assert result == {
        "id": "demo",
        "version": "0.1.0",
        "signature": "signed",
        "viewer": "viewer",
        "seed": False,
    }


def test_verify_plugin_rejects_unsigned_directory(tmp_path):
    """未签名目录默认校验失败，只有显式允许时才通过。"""
    publish = tmp_path / "LioVault"
    new_game_plugin.create_plugin(
        publish,
        "demo",
        "演示游戏",
        min_app_version="0.0.1",
    )
    # 目录布局是安装态：把源目录放进 plugins/demo/demo/，再补清单。
    installed = tmp_path / "plugins" / "demo"
    source = publish / "games" / "demo"
    target = installed / "demo"
    target.mkdir(parents=True)
    for name in ("__init__.py", "module.py"):
        (target / name).write_bytes((source / name).read_bytes())
    (installed / "plugin.json").write_bytes((source / "plugin.json").read_bytes())
    (installed / "game.json").write_bytes((source / "game.json").read_bytes())
    viewer = installed / "viewer" / "app" / "games" / "demo"
    viewer.mkdir(parents=True)
    viewer.joinpath("index.html").write_text("demo", encoding="utf-8")

    with pytest.raises(PluginError, match=r"files\.json"):
        verify_plugin._verify_directory(installed, allow_unsigned=False)
    result = verify_plugin._verify_directory(installed, allow_unsigned=True)
    assert result["signature"] == "unsigned"
