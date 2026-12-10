"""图形化插件管理 API 的 HTTP 行为。"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import host.plugin_admin as plugin_admin_module
from core.identity import PLUGIN_KEY_ID
from core.library import manifest
from core.plugins import PluginManager
from host.plugin_install import install_plugin_package
from host.server import LibraryHost, _RequestHandler
from tests.helpers import get, post, wait_until
from tools import build_plugin


def _key() -> tuple[Ed25519PrivateKey, bytes]:
    """生成只在本测试内使用的 Ed25519 密钥对。"""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return private, public


def _source_plugin(root: Path, plugin_id: str, version: str) -> Path:
    """写入插件构建工具需要的最小源码树。"""
    publish = root / "publish"
    source = publish / "games" / plugin_id
    source.mkdir(parents=True)
    (source / "plugin.json").write_text(
        json.dumps({
            "schema": 1,
            "id": plugin_id,
            "name": plugin_id.upper(),
            "version": version,
            "apiVersion": 1,
            "minAppVersion": "0.0.1",
            "entry": f"games.{plugin_id}.module:MODULE",
            "game": "game.json",
        }),
        encoding="utf-8",
    )
    (source / "game.json").write_text(
        json.dumps({"schema": 1, "id": plugin_id, "name": plugin_id.upper()}),
        encoding="utf-8",
    )
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "module.py").write_text("MODULE = 'source'\n", encoding="utf-8")
    return publish


def _package(
    root: Path,
    plugin_id: str,
    version: str,
    private_key: Ed25519PrivateKey | None,
) -> Path:
    """构建带签名或未签名的插件 ZIP。"""
    return build_plugin.build_package(
        plugin_id,
        root / "out",
        publish_root=_source_plugin(root / "source", plugin_id, version),
        private_key=private_key,
    )


def _bundled_plugin(games_root: Path, plugin_id: str, version: str) -> None:
    """写入一份内置插件清单和 game.json。"""
    plugin = games_root / plugin_id
    plugin.mkdir(parents=True)
    (plugin / "plugin.json").write_text(
        json.dumps({
            "schema": 1,
            "id": plugin_id,
            "name": plugin_id.upper(),
            "version": version,
            "apiVersion": 1,
            "minAppVersion": "0.0.1",
            "entry": f"games.{plugin_id}.module:MODULE",
            "game": "game.json",
        }),
        encoding="utf-8",
    )
    (plugin / "game.json").write_text(
        json.dumps({"schema": 1, "id": plugin_id, "name": plugin_id.upper()}),
        encoding="utf-8",
    )


@contextmanager
def _running_host(tmp_path: Path, games_root: Path, manager, *, picker=None, repository=None):
    """启动临时 HTTP 宿主并在退出时关闭。"""
    host = LibraryHost(
        tmp_path / "library",
        tmp_path / "viewer",
        games_root=games_root,
        plugins=manager,
        pick_path_fn=picker,
        plugin_repository=repository,
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


def test_plugin_list_reports_active_pending_and_lower_versions(tmp_path):
    private, public = _key()
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    _bundled_plugin(games_root, "active", "1.0.0")
    _bundled_plugin(games_root, "pending", "1.0.0")
    _bundled_plugin(games_root, "lower", "2.0.0")
    install_plugin_package(
        _package(tmp_path / "active", "active", "1.0.1", private),
        installed_root,
        public_key=public,
    )
    install_plugin_package(
        _package(tmp_path / "lower", "lower", "1.0.0", private),
        installed_root,
        public_key=public,
    )
    manager = PluginManager(games_root, installed_root=installed_root, public_key=public)
    try:
        # 模拟当前进程加载后才写入的新版本，要通过重新载入插件才会生效。
        install_plugin_package(
            _package(tmp_path / "pending", "pending", "1.0.1", private),
            installed_root,
            public_key=public,
        )
        with _running_host(tmp_path, games_root, manager) as host:
            response = get(host, "/api/plugins")

        assert response.status == 200
        document = json.loads(response.body)
        assert document["local"] is True
        assert document["appVersion"] == manager.app_version
        assert document["repository"] is None
        assert [item["id"] for item in document["plugins"]] == ["active", "lower", "pending"]
        active = document["plugins"][0]
        assert active["bundledVersion"] == "1.0.0"
        assert active["installedVersion"] == "1.0.1"
        assert active["activeVersion"] == "1.0.1"
        assert active["activeSource"] == "installed"
        assert active["pendingRestart"] is False
        assert active["note"] is None
        lower = document["plugins"][1]
        assert lower["activeSource"] == "bundled"
        assert lower["pendingRestart"] is False
        assert lower["note"] == "已安装版本低于内置版本，不会启用。"
        pending = document["plugins"][2]
        assert pending["activeVersion"] == "1.0.0"
        assert pending["activeSource"] == "bundled"
        assert pending["pendingRestart"] is True
        assert pending["note"] == "已安装新版本；重新载入插件后生效。"
        assert any("低于内置版本" in error for error in document["errors"])
        assert str(tmp_path) not in response.body.decode("utf-8")
    finally:
        manager.close()


def test_plugin_list_reports_dev_plugin_without_install_controls(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    source = _source_plugin(tmp_path / "dev", "demo", "1.2.3")
    manager = PluginManager(games_root, dev_roots=[source / "games"])
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = get(host, "/api/plugins")

        assert response.status == 200
        document = json.loads(response.body)
        assert document["repository"] is None
        assert document["plugins"] == [{
            "id": "demo",
            "name": "DEMO",
            "bundledVersion": None,
            "installedVersion": None,
            "activeVersion": "1.2.3",
            "activeSource": "dev",
            "pendingRestart": False,
            "note": "从开发目录加载，不参与安装与移除。",
        }]
        assert str(tmp_path) not in response.body.decode("utf-8")
    finally:
        manager.close()


def test_plugin_install_and_pick_use_signed_package_and_plugin_kind(tmp_path):
    private, public = _key()
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    _bundled_plugin(games_root, "demo", "1.0.0")
    manager = PluginManager(games_root, installed_root=installed_root, public_key=public)
    calls: list[str] = []
    package = _package(tmp_path / "new", "demo", "1.0.1", private)
    selected = str(tmp_path / "selected-plugin.zip")

    try:
        with _running_host(
            tmp_path,
            games_root,
            manager,
            picker=lambda kind: calls.append(kind) or selected,
        ) as host:
            picked = post(host, "/api/plugins/pick", {"ignored": True})
            installed = post(host, "/api/plugins/install", {"path": str(package)})

        assert picked.status == 200
        assert json.loads(picked.body) == {"ok": True, "path": selected}
        assert calls == ["plugin"]
        assert installed.status == 200
        assert json.loads(installed.body) == {
            "ok": True,
            "id": "demo",
            "version": "1.0.1",
            "restartRequired": False,
            "source": "offline",
            "keyId": PLUGIN_KEY_ID,
        }
        assert (installed_root / "demo" / "plugin.json").is_file()
        assert manager.get("demo") is not None
        assert manager.get("demo").version == "1.0.1"
        assert "demo" in host.allowed_games
    finally:
        manager.close()


def test_plugin_install_publishes_bundled_seed_into_empty_library(tmp_path):
    """安装自带目录快照的插件后，空库立即获得 metadata 代际。"""
    private, public = _key()
    games_root = tmp_path / "games"
    games_root.mkdir()
    source = _source_plugin(tmp_path / "seeded", "demo", "1.0.1")
    asset = b"png-bytes"
    asset_path = "assets/icon/ab/cd.png"
    index = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": {"asset_version": "v1", "catalog_hash": "hash"},
        "entries": [{
            "key": "Icon/a.png",
            "kind": "icon",
            "group": "1",
            "tags": [],
            "files": [{
                "path": asset_path,
                "role": "texture",
                "bytes": len(asset),
                "sha256": hashlib.sha256(asset).hexdigest(),
            }],
            "source_bundles": [],
            "depends_on": [],
            "complete": True,
            "ext": {},
        }],
    }
    index_data = json.dumps(index, separators=(",", ":")).encode("utf-8")
    derived = b'{"schema":1,"game":"demo"}'
    seed_root = source / "games" / "demo" / "seed"
    (seed_root / "assets" / "icon" / "ab").mkdir(parents=True)
    (seed_root / "derived").mkdir()
    (seed_root / "index.json").write_bytes(index_data)
    (seed_root / "derived" / "book.json").write_bytes(derived)
    (seed_root / "assets" / "icon" / "ab" / "cd.png").write_bytes(asset)
    descriptor = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": {"asset_version": "v1", "catalog_hash": "hash"},
        "index": "index.json",
        "entry_count": 1,
        "files": [
            {"path": "index.json", "bytes": len(index_data), "sha256": hashlib.sha256(index_data).hexdigest()},
            {"path": "derived/book.json", "bytes": len(derived), "sha256": hashlib.sha256(derived).hexdigest()},
            {"path": asset_path, "bytes": len(asset), "sha256": hashlib.sha256(asset).hexdigest()},
        ],
    }
    (seed_root / "seed.json").write_text(json.dumps(descriptor), encoding="utf-8")
    package = build_plugin.build_package(
        "demo", tmp_path / "out", publish_root=source, private_key=private
    )
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins", public_key=public)

    try:
        with _running_host(tmp_path, games_root, manager) as host:
            installed = post(host, "/api/plugins/install", {"path": str(package)})

        assert installed.status == 200
        document = json.loads(installed.body)
        assert document["seed"]["status"] == "published"
        assert document["seed"]["generation"] == "g0001"
        pointer = manifest.read_manifest(tmp_path / "library").games[0]
        assert (pointer.id, pointer.generation, pointer.metadata, pointer.complete) == (
            "demo", "g0001", True, False,
        )
        assert (tmp_path / "library" / "demo" / "derived" / "book.json").read_bytes() == derived
    finally:
        manager.close()


def test_plugin_api_repository_snapshot_and_forced_refresh(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins")

    class Repository:
        def __init__(self):
            self.forced = []

        def snapshot(self, force=False):
            self.forced.append(force)
            return {
                "url": "https://example.test/plugins.json",
                "fetchedAt": "2026-12-07T00:00:00Z",
                "stale": False,
                "error": None,
                "plugins": [],
            }

    repository = Repository()
    try:
        with _running_host(tmp_path, games_root, manager, repository=repository) as host:
            normal = get(host, "/api/plugins")
            forced = get(host, "/api/plugins?refresh=1")
        assert normal.status == forced.status == 200
        document = json.loads(normal.body)
        assert document["plugins"] == []
        assert document["repository"]["url"] == "https://example.test/plugins.json"
        assert repository.forced == [False, True]
    finally:
        manager.close()


def test_plugin_api_remote_install_jobs_are_async_and_allow_distinct_plugins(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins")

    class Repository:
        def __init__(self):
            self.entered = {key: threading.Event() for key in ("demo", "other")}
            self.release = {key: threading.Event() for key in ("demo", "other")}

        def install(self, _manager, plugin_id, version, *, progress, phase):
            if plugin_id == "bad":
                raise RuntimeError(f"下载失败: {tmp_path / 'private.zip'}")
            self.entered[plugin_id].set()
            phase("downloading")
            progress(12, 100)
            if not self.release[plugin_id].wait(timeout=5):
                raise AssertionError("测试未及时释放后台安装任务")
            phase("verifying")
            progress(100, 100)
            return {"id": plugin_id, "version": version, "path": str(tmp_path / "private")}

    repository = Repository()
    try:
        with _running_host(tmp_path, games_root, manager, repository=repository) as host:
            installed = post(host, "/api/plugins/install", {"id": "demo", "version": "1.0.1"})
            assert installed.status == 202
            first = json.loads(installed.body)["job"]
            assert first["pluginId"] == "demo"
            assert first["version"] == "1.0.1"
            assert first["state"] == "running"
            assert set(first) == {
                "id", "pluginId", "version", "state", "phase", "bytesDone",
                "bytesTotal", "error", "startedAt", "endedAt",
            }
            assert repository.entered["demo"].wait(timeout=2)
            wait_until(lambda: any(
                item["id"] == first["id"] and item["bytesDone"] == 12
                for item in json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
            ))
            duplicate = post(
                host,
                "/api/plugins/install",
                {"id": "demo", "version": "1.0.2"},
            )
            second = post(host, "/api/plugins/install", {"id": "other", "version": "2.0.0"})
            assert repository.entered["other"].wait(timeout=2)
            jobs = json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
            bad_both = post(host, "/api/plugins/install", {"path": "x.zip", "id": "demo"})
            bad_missing_version = post(host, "/api/plugins/install", {"id": "demo"})
            bad_version = post(host, "/api/plugins/install", {"id": "demo", "version": "latest"})
            failed_start = post(host, "/api/plugins/install", {"id": "bad", "version": "1.0.0"})
            assert failed_start.status == 202
            failed_id = json.loads(failed_start.body)["job"]["id"]
            wait_until(lambda: next(
                item for item in json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
                if item["id"] == failed_id
            )["state"] == "failed")
            failed_job = next(
                item for item in json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
                if item["id"] == failed_id
            )
            repository.release["demo"].set()
            repository.release["other"].set()
            wait_until(lambda: all(
                item["state"] == "done"
                for item in json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
                if item["id"] in {first["id"], json.loads(second.body)["job"]["id"]}
            ))
            completed = json.loads(get(host, "/api/plugins/jobs").body)["jobs"]
        assert duplicate.status == 409
        assert second.status == 202
        assert {item["pluginId"] for item in jobs if item["state"] == "running"} == {
            "demo", "other",
        }
        successful = [item for item in completed if item["pluginId"] in {"demo", "other"}]
        assert all(item["phase"] == "done" for item in successful)
        assert all(item["error"] is None for item in successful)
        assert failed_job["phase"] == "failed"
        assert "下载失败" in failed_job["error"]
        assert str(tmp_path).encode() not in json.dumps(failed_job).encode()
        assert bad_both.status == bad_missing_version.status == bad_version.status == 400
    finally:
        for event in repository.release.values():
            event.set()
        manager.close()


def test_offline_plugin_install_requires_repository_signing_key(tmp_path, monkeypatch):
    trusted_private, trusted_public = _key()
    third_party_private, _third_party_public = _key()
    key_id = "ed25519:" + hashlib.sha256(trusted_public).hexdigest()[:16]
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    _bundled_plugin(games_root, "demo", "1.0.0")
    trusted_package = _package(tmp_path / "trusted", "demo", "1.0.1", trusted_private)
    third_party_package = _package(
        tmp_path / "third-party", "demo", "1.0.2", third_party_private
    )
    monkeypatch.setattr(
        "core.identity.PLUGIN_PUBLIC_KEY",
        base64.b64encode(trusted_public).decode("ascii"),
    )
    monkeypatch.setattr("core.identity.PLUGIN_KEY_ID", key_id)
    manager = PluginManager(
        games_root,
        installed_root=installed_root,
        plugin_key_id=key_id,
    )
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            rejected = post(host, "/api/plugins/install", {"path": str(third_party_package)})
            accepted = post(host, "/api/plugins/install", {"path": str(trusted_package)})
        assert rejected.status == 400
        assert "签名" in rejected.body.decode("utf-8")
        assert accepted.status == 200
        assert json.loads(accepted.body) == {
            "ok": True,
            "id": "demo",
            "version": "1.0.1",
            "restartRequired": False,
            "source": "offline",
            "keyId": key_id,
        }
        assert (installed_root / "demo" / "plugin.json").is_file()
    finally:
        manager.close()


@pytest.mark.parametrize("tamper", [False, True], ids=["unsigned", "tampered"])
def test_plugin_install_rejects_invalid_package_without_replacing_existing(
    tmp_path, tamper
):
    private, public = _key()
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    _bundled_plugin(games_root, "demo", "1.0.0")
    original = _package(tmp_path / "original", "demo", "1.0.0", private)
    install_plugin_package(original, installed_root, public_key=public)
    original_module = (installed_root / "demo" / "demo" / "module.py").read_text(
        encoding="utf-8"
    )
    manager = PluginManager(games_root, installed_root=installed_root, public_key=public)
    candidate = _package(
        tmp_path / "candidate",
        "demo",
        "1.0.1",
        private if tamper else None,
    )
    if tamper:
        changed = tmp_path / "changed.zip"
        with zipfile.ZipFile(candidate) as source, zipfile.ZipFile(changed, "w") as target:
            for info in source.infolist():
                data = source.read(info.filename)
                if info.filename == "demo/module.py":
                    data = b"MODULE = 'changed'\n"
                target.writestr(info, data)
        candidate = changed

    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = post(host, "/api/plugins/install", {"path": str(candidate)})

        message = response.body.decode("utf-8")
        assert response.status == 400
        assert "签名" in message if not tamper else "哈希" in message
        assert (installed_root / "demo" / "demo" / "module.py").read_text(
            encoding="utf-8"
        ) == original_module
    finally:
        manager.close()


@pytest.mark.parametrize("bundled", [True, False], ids=["with-bundled", "without-bundled"])
def test_plugin_remove_succeeds_and_requires_restart(tmp_path, bundled):
    private, public = _key()
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    games_root.mkdir()
    if bundled:
        _bundled_plugin(games_root, "demo", "1.0.0")
    install_plugin_package(
        _package(tmp_path / "installed", "demo", "1.0.1", private),
        installed_root,
        public_key=public,
    )
    manager = PluginManager(games_root, installed_root=installed_root, public_key=public)
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = post(host, "/api/plugins/remove", {"id": "demo"})
            status = get(host, "/api/plugins")

        assert response.status == 200
        assert json.loads(response.body) == {
            "ok": True,
            "id": "demo",
            "restartRequired": False,
        }
        assert not (installed_root / "demo").exists()
        plugin_rows = json.loads(status.body)["plugins"]
        if bundled:
            plugin = plugin_rows[0]
            assert plugin["installedVersion"] is None
            assert plugin["activeVersion"] == "1.0.0"
            assert plugin["activeSource"] == "bundled"
            assert plugin["pendingRestart"] is False
            assert plugin["note"] is None
        else:
            assert plugin_rows == []
            assert manager.get("demo") is None
    finally:
        manager.close()


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/plugins/install", {"path": "package.zip"}),
        ("/api/plugins/install", {"id": "demo", "version": "1.0.1"}),
        ("/api/plugins/jobs", {}),
        ("/api/plugins/remove", {"id": "demo"}),
        ("/api/plugins/pick", {}),
    ],
)
def test_plugin_mutations_reject_nonlocal_clients(tmp_path, monkeypatch, path, payload):
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    _bundled_plugin(games_root, "demo", "1.0.0")
    manager = PluginManager(games_root, installed_root=installed_root)
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)
    try:
        with _running_host(
            tmp_path,
            games_root,
            manager,
            picker=lambda _kind: "selected.zip",
        ) as host:
            response = post(host, path, payload)
        assert response.status == 403
    finally:
        manager.close()


def test_plugin_api_returns_503_when_manager_or_install_root_is_missing(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    with _running_host(tmp_path, games_root, None) as host:
        response = get(host, "/api/plugins")
    assert response.status == 503

    manager = PluginManager(games_root, installed_root=None)
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            install_response = post(host, "/api/plugins/install", {"path": "package.zip"})
            remove_response = post(host, "/api/plugins/remove", {"id": "demo"})
            pick_response = post(host, "/api/plugins/pick", {})
        assert install_response.status == 503
        assert remove_response.status == 503
        assert pick_response.status == 503
    finally:
        manager.close()


def test_plugin_list_is_local_only(tmp_path, monkeypatch):
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins")
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = get(host, "/api/plugins")
        assert response.status == 403
    finally:
        manager.close()


def test_plugin_jobs_are_local_only(tmp_path, monkeypatch):
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins")
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = get(host, "/api/plugins/jobs")
        assert response.status == 403
    finally:
        manager.close()


def test_plugin_api_validates_payload_and_unknown_routes(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    manager = PluginManager(games_root, installed_root=tmp_path / "plugins")
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            invalid = post(host, "/api/plugins/install", {"path": "x.zip", "extra": 1})
            wrong_method = get(host, "/api/plugins/remove")
            unknown = get(host, "/api/plugins/unknown")
            jobs_wrong_method = post(host, "/api/plugins/jobs", {})
        assert invalid.status == 400
        assert wrong_method.status == 405
        assert wrong_method.headers["Allow"] == "POST"
        assert unknown.status == 404
        assert jobs_wrong_method.status == 405
    finally:
        manager.close()


def test_plugin_list_rejects_linked_installed_directory(tmp_path, monkeypatch):
    games_root = tmp_path / "games"
    installed_root = tmp_path / "plugins"
    games_root.mkdir()
    linked = installed_root / "linked"
    linked.mkdir(parents=True)
    manager = PluginManager(games_root, installed_root=installed_root)
    real_is_link = plugin_admin_module.is_link
    monkeypatch.setattr(plugin_admin_module, "is_link", lambda path: Path(path) == linked)
    try:
        with _running_host(tmp_path, games_root, manager) as host:
            response = get(host, "/api/plugins")
        document = json.loads(response.body)
        assert response.status == 200
        assert document["plugins"] == []
        assert any("plugins/linked" in error and "链接" in error for error in document["errors"])
    finally:
        manager.close()
        monkeypatch.setattr(plugin_admin_module, "is_link", real_is_link)
