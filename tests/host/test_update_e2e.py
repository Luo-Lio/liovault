"""程序更新端到端：假 GitHub Release → 下载 → 安装 → 回滚。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.update.release import MANIFEST_ASSET_NAME, SIGNATURE_ASSET_NAME
from host.app_update import _REQUIRED_SOURCE_FILES, AppUpdateService
from host.update_helper import apply_update


class _Response:
    """只实现更新代码用到的响应接口；``read`` 必须推进偏移。"""

    def __init__(self, body: bytes):
        self.stream = io.BytesIO(body)

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self.stream.read()
        return self.stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeGitHub:
    """按完整 URL 返回假 GitHub API、清单与程序包。"""

    def __init__(self, documents: dict[str, bytes]):
        self.documents = documents
        self.urls: list[str] = []

    def open(self, request, timeout=None):
        url = getattr(request, "full_url", str(request))
        self.urls.append(url)
        if url not in self.documents:
            raise AssertionError(f"未准备的 URL: {url}")
        return _Response(self.documents[url])


def _source_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _install_source(install_root: Path, marker: bytes) -> None:
    for relative in _REQUIRED_SOURCE_FILES:
        path = install_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old", encoding="utf-8")
    (install_root / "version-marker.txt").write_bytes(marker)


def _arg(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def _wait_download(service: AppUpdateService) -> None:
    thread = service._download_thread
    assert thread is not None
    thread.join(timeout=5)
    assert not thread.is_alive()


def _release_documents() -> tuple[dict[str, bytes], bytes, bytes]:
    """构造一份已签名的假 Release，返回文档、公钥与源码包。"""
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    files = {
        relative: f"new {relative}".encode()
        for relative in _REQUIRED_SOURCE_FILES
    }
    files["version-marker.txt"] = b"new version"
    payload = _source_zip(files)
    payload_sha = hashlib.sha256(payload).hexdigest()
    manifest = {
        "schema": 1,
        "version": "0.2.0",
        "notes": "## 更新内容\n\n- **更新中心**上线\n- 修复[回滚](https://example.test/help)",
        "publishedAt": "2026-11-13T00:00:00Z",
        "destructive": False,
        "minVersion": "0.1.0",
        "keyId": "",
        "assets": {
            "source": {
                "name": "liovault-0.2.0-source.zip",
                "sha256": payload_sha,
                "size": len(payload),
            },
        },
    }
    manifest_raw = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    signature = base64.b64encode(private.sign(manifest_raw)).decode("ascii")
    release_doc = {
        "tag_name": "v0.2.0",
        "html_url": "https://github.com/example/repo/releases/tag/v0.2.0",
        "published_at": "2026-11-13T00:00:00Z",
        "assets": [
            {
                "name": MANIFEST_ASSET_NAME,
                "browser_download_url": "https://example.test/update.json",
                "size": len(manifest_raw),
            },
            {
                "name": SIGNATURE_ASSET_NAME,
                "browser_download_url": "https://example.test/update.sig",
                "size": len(signature),
            },
            {
                "name": "liovault-0.2.0-source.zip",
                "browser_download_url": "https://example.test/source.zip",
                "size": len(payload),
            },
        ],
    }
    documents = {
        "https://api.github.com/repos/example/repo/releases/latest": json.dumps(
            release_doc, ensure_ascii=False
        ).encode("utf-8"),
        "https://example.test/update.json": manifest_raw,
        "https://example.test/update.sig": signature.encode("ascii"),
        "https://example.test/source.zip": payload,
    }
    return documents, public, payload


def test_fake_github_release_install_and_rollback(tmp_path):
    """从假 GitHub 源走完检查、下载、安装与回滚，安装目录真实替换。"""
    install_root = tmp_path / "install" / "LioVault"
    _install_source(install_root, b"old version")
    documents, public_key, payload = _release_documents()
    opener = _FakeGitHub(documents)
    commands = []
    service = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.1.0",
        repo="example/repo",
        opener=opener,
        public_key=public_key,
        spawn=lambda command, **kwargs: commands.append((command, kwargs)),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve", "--library", "../library"],
    )

    status = service.check()
    assert status["state"] == "available"
    assert status["release"]["version"] == "0.2.0"
    assert "更新中心" in status["release"]["notes"]
    assert status["release"]["publishedAt"] == "2026-11-13T00:00:00Z"

    assert service.download()["download"]["state"] == "downloading"
    _wait_download(service)
    downloaded = service.status()
    assert downloaded["download"]["state"] == "downloaded"
    assert downloaded["download"]["done"] == len(payload)

    installed = service.install("0.2.0")
    assert installed["state"] == "installing"
    assert len(commands) == 1
    command, _kwargs = commands[0]
    assert _arg(command, "--mode") == "install"

    staged = Path(_arg(command, "--staged"))
    backup = Path(_arg(command, "--backup"))
    result_path = Path(_arg(command, "--result"))
    assert staged.is_dir()
    assert result_path.name == "result.json"

    result = apply_update(
        mode="install",
        kind="source",
        target=str(install_root),
        staged=str(staged),
        backup=str(backup),
        version="0.2.0",
        result_path=str(result_path),
    )
    assert result["ok"] is True
    assert (install_root / "version-marker.txt").read_bytes() == b"new version"
    assert (backup / "version-marker.txt").read_bytes() == b"old version"
    assert json.loads(result_path.read_text(encoding="utf-8"))["ok"] is True

    restarted = AppUpdateService(
        data_root=tmp_path / "data",
        install_root=install_root,
        kind="source",
        version="0.2.0",
        repo="example/repo",
        opener=opener,
        public_key=public_key,
        spawn=lambda command, **kwargs: commands.append((command, kwargs)),
        shutdown=lambda: None,
        restart_args=["python", "-m", "collector.cli", "serve"],
    )
    after = restarted.status()
    assert after["currentVersion"] == "0.2.0"
    assert after["backup"]["available"] is True

    rollback_commands = []
    restarted.spawn = lambda command, **kwargs: rollback_commands.append((command, kwargs))
    restarted.rollback("rollback")
    assert len(rollback_commands) == 1
    rollback_command, _kwargs = rollback_commands[0]
    rollback_staged = Path(_arg(rollback_command, "--staged"))
    rollback_failed = Path(_arg(rollback_command, "--backup"))
    rollback_result = apply_update(
        mode="rollback",
        kind="source",
        target=str(install_root),
        staged=str(rollback_staged),
        backup=str(rollback_failed),
        version="0.1.0",
        result_path=str(result_path),
    )
    assert rollback_result["ok"] is True
    assert (install_root / "version-marker.txt").read_bytes() == b"old version"
    assert (rollback_failed / "version-marker.txt").read_bytes() == b"new version"
