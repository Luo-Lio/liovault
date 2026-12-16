"""在线插件索引、下载校验与安装行为。"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import host.plugin_repository as plugin_repository_module
from core.version import APP_VERSION
from host.plugin_repository import PluginRepository, PluginRepositoryError, parse_plugin_index


def _entry(**overrides):
    entry = {
        "id": "demo",
        "name": "演示插件",
        "version": "1.2.3",
        "apiVersion": 1,
        "minAppVersion": APP_VERSION,
        "url": "https://example.test/releases/demo-1.2.3.zip",
        "sha256": "a" * 64,
        "size": 123,
    }
    entry.update(overrides)
    return entry


def _index(*entries):
    return {"schema": 1, "generatedAt": "2026-12-07T00:00:00Z", "plugins": list(entries)}


def _package_bytes(plugin_id="demo", version="1.2.3"):
    manifest = {
        "schema": 1,
        "id": plugin_id,
        "name": "演示插件",
        "version": version,
        "apiVersion": 1,
        "minAppVersion": "0.0.1",
        "entry": f"games.{plugin_id}.module:MODULE",
    }
    from io import BytesIO

    output = BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("plugin.json", json.dumps(manifest))
    return output.getvalue()


def test_parse_plugin_index_validates_and_marks_compatibility():
    parsed = parse_plugin_index(
        _index(
            _entry(notes="修复资源加载"),
            _entry(
                id="next",
                minAppVersion="0.8.0",
                url="https://example.test/releases/next.zip?download=1",
            ),
        ),
        app_version=APP_VERSION,
    )
    assert parsed[0]["compatible"] is True
    assert parsed[0]["reason"] is None
    assert parsed[0]["status"] == "released"
    assert parsed[0]["notes"] == "修复资源加载"
    assert parsed[1]["compatible"] is False
    assert parsed[1]["reason"] == f"需要主程序 0.8.0 或更高版本，当前 {APP_VERSION}"

    paused = parse_plugin_index(
        _index(_entry(status="paused", statusNote="等待验收")),
        app_version=APP_VERSION,
    )[0]
    assert paused["status"] == "paused"
    assert paused["statusNote"] == "等待验收"

    labelled = parse_plugin_index(
        _index(_entry(
            status="paused",
            statusText="待发布",
            statusNote="正式发布前不可下载安装。",
        )),
        app_version=APP_VERSION,
    )[0]
    assert labelled["status"] == "paused"
    assert labelled["statusText"] == "待发布"
    assert labelled["statusNote"] == "正式发布前不可下载安装。"


@pytest.mark.parametrize(
    "document,match",
    [
        ({"schema": True, "plugins": []}, "schema"),
        ({"schema": 1, "plugins": {}}, "plugins 必须是数组"),
        (_index(_entry(id="../escape")), "id 格式"),
        (_index(_entry(version="1.0")), "version 必须是三段"),
        (_index(_entry(apiVersion=True)), "apiVersion 必须是正整数"),
        (_index(_entry(apiVersion=0)), "apiVersion 必须是正整数"),
        (_index(_entry(minAppVersion="v1.2.3")), "minAppVersion"),
        (_index(_entry(url="http://example.test/a.zip")), "HTTPS"),
        (_index(_entry(url="https://example.test/a.tar")), "zip"),
        (_index(_entry(sha256="A" * 64)), "小写十六进制"),
        (_index(_entry(size=True)), "size 必须"),
        (_index(_entry(size=0)), "size 必须"),
        (_index(_entry(notes=4)), "notes 必须是字符串"),
        (_index(_entry(status="pending")), "status 只能是 released 或 paused"),
        (_index(_entry(status=[])), "status 只能是 released 或 paused"),
        (_index(_entry(statusText="")), "statusText 必须是非空字符串"),
        (_index(_entry(statusText=4)), "statusText 必须是非空字符串"),
        (_index(_entry(statusNote="")), "statusNote 必须是非空字符串"),
        (_index(_entry(statusNote=4)), "statusNote 必须是非空字符串"),
    ],
)
def test_parse_plugin_index_rejects_invalid_fields(document, match):
    with pytest.raises(PluginRepositoryError, match=match):
        parse_plugin_index(document, app_version=APP_VERSION)


def test_parse_plugin_index_keeps_unknown_api_version_as_incompatible_record():
    parsed = parse_plugin_index(
        _index(
            _entry(),
            _entry(id="next", apiVersion=2, minAppVersion="0.0.1"),
        ),
        app_version=APP_VERSION,
    )

    assert parsed[0]["compatible"] is True
    assert parsed[1]["compatible"] is False
    assert parsed[1]["apiVersion"] == 2
    assert "API 版本 2" in parsed[1]["reason"]
    assert "当前支持 1" in parsed[1]["reason"]


def test_parse_plugin_index_rejects_duplicate_ids_and_large_packages():
    with pytest.raises(PluginRepositoryError, match="重复 id"):
        parse_plugin_index(_index(_entry(), _entry(version="1.2.4")))
    with pytest.raises(PluginRepositoryError, match="size 必须"):
        parse_plugin_index(_index(_entry(size=512 * 1024 * 1024 + 1)))
    with pytest.raises(PluginRepositoryError, match="签名密钥标识"):
        parse_plugin_index({**_index(_entry()), "keyId": "ed25519:third-party"})


def _versioned_entry():
    def version(version, **overrides):
        item = {
            "version": version,
            "apiVersion": 1,
            "minAppVersion": APP_VERSION,
            "url": f"https://example.test/releases/demo-{version}.zip",
            "sha256": "b" * 64,
            "size": 42,
        }
        item.update(overrides)
        return item

    return {
        "id": "demo",
        "name": "演示插件",
        "status": "released",
        **version("1.2.0", sha256="a" * 64),
        "versions": [
            version("1.0.0"),
            version(
                "1.2.0",
                sha256="a" * 64,
            ),
            version(
                "1.1.0",
                channel="canary",
                minAppVersion="0.8.0",
            ),
        ],
    }


def test_parse_plugin_index_accepts_version_history_and_marks_each_version():
    parsed = parse_plugin_index(_index(_versioned_entry()), app_version=APP_VERSION)[0]

    assert parsed["version"] == "1.2.0"
    assert [item["version"] for item in parsed["versions"]] == ["1.2.0", "1.1.0", "1.0.0"]
    latest, canary, old = parsed["versions"]
    assert latest["compatible"] is True
    assert canary["channel"] == "canary"
    assert canary["compatible"] is False
    assert "主程序 0.8.0" in canary["reason"]
    assert "channel" not in old
    assert old["compatible"] is True


@pytest.mark.parametrize(
    "mutate,match",
    [
        (lambda item: item.update(versions=[]), "必须是非空数组"),
        (lambda item: item["versions"][2].update(version="1.2.0"), "重复版本"),
        (lambda item: item["versions"][2].update(channel="beta"), "channel 只能是"),
        (lambda item: item["versions"][2].update(yanked="yes"), "yanked 必须是布尔值"),
        (
            lambda item: item["versions"][2].update(yanked=True, yankedReason=" "),
            "yankedReason 必须是非空字符串",
        ),
        (lambda item: item.update(channel="canary"), "顶层不能带 channel"),
        (
            lambda item: item.update(version="1.3.0"),
            "version 必须出现在 versions 中",
        ),
    ],
)
def test_parse_plugin_index_rejects_invalid_version_history(mutate, match):
    entry = _versioned_entry()
    mutate(entry)
    with pytest.raises(PluginRepositoryError, match=match):
        parse_plugin_index(_index(entry), app_version=APP_VERSION)


def test_parse_plugin_index_rejects_top_version_marked_canary_or_yanked():
    entry = _versioned_entry()
    next(
        item for item in entry["versions"] if item["version"] == entry["version"]
    )["channel"] = "canary"
    with pytest.raises(PluginRepositoryError, match="不能是预发布或已撤回"):
        parse_plugin_index(_index(entry), app_version=APP_VERSION)

    entry = _versioned_entry()
    next(
        item for item in entry["versions"] if item["version"] == entry["version"]
    )["yanked"] = True
    with pytest.raises(PluginRepositoryError, match="不能是预发布或已撤回"):
        parse_plugin_index(_index(entry), app_version=APP_VERSION)


def test_snapshot_marks_wrong_key_index_unavailable():
    repository = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: {
            **_index(_entry()),
            "keyId": "ed25519:third-party",
        },
    )

    snapshot = repository.snapshot()

    assert snapshot["plugins"] == []
    assert snapshot["stale"] is False
    assert snapshot["error"] == "在线插件清单的签名密钥标识与受信插件仓库不匹配。"


def test_repository_cache_force_refresh_and_stale_failure(monkeypatch):
    now = [100.0]
    calls = []
    should_fail = [False]

    def fetch(_url):
        calls.append("fetch")
        if should_fail[0]:
            raise OSError("offline")
        return _index(_entry())

    monkeypatch.setattr(plugin_repository_module.time, "monotonic", lambda: now[0])
    repository = PluginRepository("https://example.test/plugins.json", fetch_json=fetch)
    first = repository.snapshot()
    assert first["stale"] is False
    assert first["error"] is None
    assert first["fetchedAt"].endswith("Z")

    first["plugins"].clear()
    assert repository.snapshot()["plugins"]
    assert len(calls) == 1
    assert repository.snapshot(force=True)["plugins"]
    assert len(calls) == 2

    now[0] += 301
    should_fail[0] = True
    stale = repository.snapshot()
    assert stale["stale"] is True
    assert stale["error"]
    assert stale["plugins"][0]["id"] == "demo"
    assert repository.snapshot()["error"] == stale["error"]
    assert len(calls) == 3, "失败后的负缓存应阻止重复联网"
    now[0] += plugin_repository_module.PLUGIN_REPOSITORY_FAILURE_CACHE_SECONDS + 1
    repository.snapshot()
    assert len(calls) == 4, "负缓存过期后应重新尝试联网"

    empty = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: (_ for _ in ()).throw(OSError("offline")),
    ).snapshot()
    assert empty["plugins"] == []
    assert empty["error"]
    assert empty["fetchedAt"] is None


def test_repository_install_checks_hash_size_download_and_compatibility(tmp_path, monkeypatch):
    raw = _package_bytes()
    manager = SimpleNamespace(
        app_version=APP_VERSION,
        installed_root=tmp_path / "plugins",
        public_key=b"test-key",
    )
    calls = []
    monkeypatch.setattr(
        plugin_repository_module,
        "install_plugin_package",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {
            "id": "demo", "version": "1.2.3", "path": "ignored",
        },
    )

    def entry_for(package=raw, **overrides):
        entry = _entry(sha256=hashlib.sha256(package).hexdigest(), size=len(package))
        entry.update(overrides)
        return entry

    repository = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for()),
        download=lambda _url, target, _limit: Path(target).write_bytes(raw),
    )
    progress = []
    phases = []
    result = repository.install(
        manager,
        "demo",
        "1.2.3",
        progress=lambda done, total: progress.append((done, total)),
        phase=phases.append,
    )
    assert result["id"] == "demo"
    assert progress == [(0, len(raw)), (len(raw), len(raw))]
    assert phases == ["checking", "downloading", "verifying", "installing"]
    assert calls[0][0][1] == manager.installed_root
    assert calls[0][1] == {"public_key": b"test-key", "app_version": APP_VERSION}
    assert not Path(calls[0][0][0]).exists(), "临时下载文件应在安装后清理"

    mismatch = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for(sha256="0" * 64)),
        download=lambda _url, target, _limit: Path(target).write_bytes(raw),
    )
    with pytest.raises(PluginRepositoryError, match="SHA-256"):
        mismatch.install(manager, "demo", "1.2.3")

    too_large = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for(size=len(raw) - 1)),
        download=lambda _url, target, _limit: Path(target).write_bytes(raw),
    )
    with pytest.raises(PluginRepositoryError, match="超过清单声明大小"):
        too_large.install(manager, "demo", "1.2.3")

    failed_download = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for()),
        download=lambda *_args: (_ for _ in ()).throw(OSError("download failed")),
    )
    with pytest.raises(PluginRepositoryError, match="下载失败"):
        failed_download.install(manager, "demo", "1.2.3")

    incompatible = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for(minAppVersion="0.8.0")),
        download=lambda *_args: pytest.fail("不兼容插件不得开始下载"),
    )
    with pytest.raises(PluginRepositoryError, match="需要主程序"):
        incompatible.install(manager, "demo", "1.2.3")

    paused = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for(status="paused")),
        download=lambda *_args: pytest.fail("不可下载的插件不得开始下载"),
    )
    with pytest.raises(PluginRepositoryError, match="当前暂不可安装"):
        paused.install(manager, "demo", "1.2.3")

    labelled = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry_for(
            status="paused",
            statusText="待发布",
            statusNote="正式发布前不可下载安装。",
        )),
        download=lambda *_args: pytest.fail("不可下载的插件不得开始下载"),
    )
    with pytest.raises(PluginRepositoryError, match="暂不可安装：正式发布前不可下载安装"):
        labelled.install(manager, "demo", "1.2.3")


def test_repository_install_can_pin_old_version_and_refuses_yanked(
    tmp_path,
    monkeypatch,
):
    def package(version):
        return _package_bytes(version=version)

    old_raw = package("1.0.0")
    new_raw = package("1.2.0")
    manager = SimpleNamespace(
        app_version=APP_VERSION,
        installed_root=tmp_path / "plugins",
        public_key=b"test-key",
    )
    installed = []
    monkeypatch.setattr(
        plugin_repository_module,
        "install_plugin_package",
        lambda *args, **kwargs: installed.append(args[0]) or {
            "id": "demo", "version": "1.0.0", "path": "ignored",
        },
    )
    downloads = []

    def download(url, target, _limit):
        downloads.append(url)
        Path(target).write_bytes(old_raw if url.endswith("demo-1.0.0.zip") else new_raw)

    def version(version, raw, **overrides):
        item = {
            "version": version,
            "apiVersion": 1,
            "minAppVersion": APP_VERSION,
            "url": f"https://example.test/releases/demo-{version}.zip",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
        }
        item.update(overrides)
        return item

    entry = {
        "id": "demo",
        "name": "演示插件",
        "status": "released",
        **version("1.2.0", new_raw),
        "versions": [
            version("1.2.0", new_raw),
            version("1.1.0", old_raw, yanked=True, yankedReason="启动崩溃"),
            version("1.0.0", old_raw),
        ],
    }
    repository = PluginRepository(
        "https://example.test/plugins.json",
        fetch_json=lambda _url: _index(entry),
        download=download,
    )

    result = repository.install(manager, "demo", "1.0.0")
    assert result["version"] == "1.0.0"
    assert downloads == ["https://example.test/releases/demo-1.0.0.zip"]
    assert len(installed) == 1

    with pytest.raises(PluginRepositoryError, match="已撤回：启动崩溃"):
        repository.install(manager, "demo", "1.1.0")
    with pytest.raises(PluginRepositoryError, match=r"没有 demo 9\.9\.9"):
        repository.install(manager, "demo", "9.9.9")
    assert downloads == ["https://example.test/releases/demo-1.0.0.zip"]


def test_default_download_reports_each_chunk_progress(tmp_path, monkeypatch):
    class Response:
        def __init__(self):
            self.chunks = [b"1234", b"5678", b""]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def geturl(self):
            return "https://example.test/plugin.zip"

        def read(self, _size):
            return self.chunks.pop(0)

    monkeypatch.setattr(
        plugin_repository_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    progress = []
    target = tmp_path / "plugin.zip"

    plugin_repository_module._default_download(
        "https://example.test/plugin.zip",
        target,
        10,
        progress=lambda done, total: progress.append((done, total)),
    )

    assert target.read_bytes() == b"12345678"
    assert progress == [(0, 10), (4, 10), (8, 10)]


def test_default_transport_uses_injected_opener(tmp_path, monkeypatch):
    """注入的 opener（可带代理）是清单与插件包的出口，不再走默认 urlopen。"""
    index_body = json.dumps(_index()).encode("utf-8")
    package = _package_bytes()
    seen = []

    class Response:
        def __init__(self, url, body):
            self._url = url
            self._body = body
            self._sent = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def geturl(self):
            return self._url

        def read(self, _size=-1):
            if self._sent:
                return b""
            self._sent = True
            return self._body

    class Opener:
        def open(self, request, timeout=None):
            url = request.full_url
            seen.append((url, timeout))
            return Response(url, index_body if url.endswith("plugins.json") else package)

    monkeypatch.setattr(
        plugin_repository_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("不应走默认 urlopen")),
    )
    opener = Opener()
    repository = PluginRepository("https://example.test/plugins.json", opener=opener)
    assert repository.snapshot()["error"] is None

    target = tmp_path / "plugin.zip"
    plugin_repository_module._default_download(
        "https://example.test/plugin.zip", target, len(package), opener=opener
    )
    assert target.read_bytes() == package
    assert seen == [
        ("https://example.test/plugins.json", 5),
        ("https://example.test/plugin.zip", 5),
    ]
