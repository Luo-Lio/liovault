"""更新包构建:源码 zip 布局、清单序列化、签名与资产摘要。"""

from __future__ import annotations

import base64
import json
import zipfile

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.update.release import parse_release_manifest, verify_manifest_signature
from tools import build_update


def _source_tree(root):
    files = {
        "collector/cli.py": "print('cli')\n",
        "core/version.py": 'APP_VERSION = "0.2.0"\n',
        "viewer/index.html": "<!doctype html>\n",
        "games/index.json": '{"games": []}\n',
        "README.md": "readme\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return files


def test_source_zip_keeps_layout_and_skips_caches(tmp_path):
    root = tmp_path / "LioVault"
    files = _source_tree(root)
    cache = root / "core" / "__pycache__" / "version.cpython-312.pyc"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cache")

    output = build_update.build_source_zip(root, tmp_path / "out.zip")
    with zipfile.ZipFile(output) as archive:
        names = archive.namelist()
        assert sorted(names) == sorted(files)
        assert archive.read("collector/cli.py") == (root / "collector" / "cli.py").read_bytes()


def test_source_zip_includes_sibling_vendor(tmp_path):
    """仓库根的 vendor 打进源码包,源码安装也能加载 Spine/Live2D。"""
    root = tmp_path / "LioVault"
    _source_tree(root)
    vendor = tmp_path / "vendor" / "spine" / "spine-webgl.js"
    vendor.parent.mkdir(parents=True)
    vendor.write_text("window.spine = {};", encoding="utf-8")

    output = build_update.build_source_zip(root, tmp_path / "out.zip")
    with zipfile.ZipFile(output) as archive:
        assert archive.read("vendor/spine/spine-webgl.js") == b"window.spine = {};"


def test_source_zip_skips_runtime_library_directories(tmp_path):
    """运行期 data/local 目录不进入源码包，避免把游戏素材带上 GitHub。"""
    root = tmp_path / "LioVault"
    _source_tree(root)
    media = root / "data" / "library-root" / "story.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"not program source")

    output = build_update.build_source_zip(root, tmp_path / "out.zip")
    with zipfile.ZipFile(output) as archive:
        assert "data/library-root/story.mp4" not in archive.namelist()


def test_source_zip_skips_local_tool_directories(tmp_path):
    """本机浏览器快照与工具缓存不进入源码包。"""
    root = tmp_path / "LioVault"
    _source_tree(root)
    for relative in (
        ".openchamber/screenshots/page.jpg",
        ".playwright-mcp/snapshot.png",
        ".pytest-deps/cache.json",
        ".workbuddy/session.json",
    ):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"local only")

    output = build_update.build_source_zip(root, tmp_path / "out.zip")
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
    for prefix in (".openchamber/", ".playwright-mcp/", ".pytest-deps/", ".workbuddy/"):
        assert not any(name.startswith(prefix) for name in names)


def test_source_zip_requires_vendor_when_requested(tmp_path):
    """发布构建要求 vendor 时,缺少同级目录直接失败。"""
    root = tmp_path / "LioVault"
    _source_tree(root)

    with pytest.raises(build_update.BuildError, match="vendor"):
        build_update.build_source_zip(root, tmp_path / "out.zip", require_vendor=True)


def test_build_requires_vendor_for_source_package(tmp_path):
    """``build()`` 把 vendor 要求传给源码打包。"""
    root = tmp_path / "LioVault"
    _source_tree(root)

    with pytest.raises(build_update.BuildError, match="vendor"):
        build_update.build(
            version="0.2.0",
            notes="",
            published_at="",
            destructive=False,
            min_version="",
            private_key=_private_key(),
            out=tmp_path / "release",
            exe=None,
            source_root=root,
            require_vendor=True,
        )


def test_source_zip_refuses_oversized_file(tmp_path):
    """超过源码文件上限时按疑似游戏素材拒绝打包。"""
    root = tmp_path / "LioVault"
    _source_tree(root)
    large = root / "assets" / "large.bin"
    large.parent.mkdir(parents=True)
    with open(large, "wb") as stream:
        stream.truncate(build_update.MAX_SOURCE_FILE_BYTES + 1)
    with pytest.raises(build_update.BuildError, match="超大文件"):
        build_update.build_source_zip(root, tmp_path / "out.zip")


def test_source_zip_refuses_missing_required_file(tmp_path):
    root = tmp_path / "LioVault"
    _source_tree(root)
    (root / "games" / "index.json").unlink()
    with pytest.raises(build_update.BuildError, match="必需文件"):
        build_update.build_source_zip(root, tmp_path / "out.zip")


def test_source_zip_refuses_credentials(tmp_path):
    root = tmp_path / "LioVault"
    _source_tree(root)
    (root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    with pytest.raises(build_update.BuildError, match="凭据"):
        build_update.build_source_zip(root, tmp_path / "out.zip")


def _private_key():
    return Ed25519PrivateKey.generate()


def test_build_writes_manifest_and_signature(tmp_path):
    root = tmp_path / "LioVault"
    _source_tree(root)
    exe = tmp_path / "dsv.exe"
    exe.write_bytes(b"MZ fake program")
    key = _private_key()
    out = tmp_path / "release"

    result = build_update.build(
        version="0.2.0",
        notes="新增更新中心。\n\n保留上一版可回滚。",
        published_at="2026-11-13T00:00:00Z",
        destructive=True,
        min_version="0.1.0",
        private_key=key,
        out=out,
        exe=exe,
        source_root=root,
    )

    raw = result["manifest"].read_bytes()
    signature = result["signature"].read_text(encoding="ascii")
    public_raw = key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    verify_manifest_signature(raw, signature, public_key=public_raw)

    release = parse_release_manifest(raw)
    assert release.version == "0.2.0"
    assert release.destructive is True
    assert release.min_version == "0.1.0"
    assert release.key_id == build_update.key_id(public_raw)
    assert set(release.assets) == {"source", "frozen"}

    doc = json.loads(raw)
    assert doc["notes"].startswith("新增更新中心")
    assert doc["assets"]["source"]["name"] == "liovault-0.2.0-source.zip"
    assert doc["assets"]["frozen"]["name"] == "liovault-0.2.0.exe"
    for kind, asset in doc["assets"].items():
        path = out / asset["name"]
        assert path.stat().st_size == asset["size"]
        assert build_update.sha256_file(path) == asset["sha256"]
        assert result["assets"][kind]["sha256"] == asset["sha256"]

    # 清单签名用的是原始 base64 64 字节,不是 URL 安全变体。
    assert len(base64.b64decode(signature.strip())) == 64


def test_build_accepts_onedir_folder_as_zip_asset(tmp_path):
    """onedir 文件夹打成 zip 冻结资产,内容直接位于 zip 根。"""
    root = tmp_path / "LioVault"
    _source_tree(root)
    folder = tmp_path / "dsv"
    (folder / "_internal").mkdir(parents=True)
    (folder / "dsv.exe").write_bytes(b"MZ fake onedir program")
    (folder / "_internal" / "base_library.zip").write_bytes(b"runtime")
    out = tmp_path / "release"

    result = build_update.build(
        version="0.2.0",
        notes="",
        published_at="2026-12-13T00:00:00Z",
        destructive=False,
        min_version="",
        private_key=_private_key(),
        out=out,
        exe=folder,
        source_root=root,
    )

    doc = json.loads(result["manifest"].read_bytes())
    assert doc["assets"]["frozen"]["name"] == "liovault-0.2.0.zip"
    with zipfile.ZipFile(out / "liovault-0.2.0.zip") as archive:
        assert set(archive.namelist()) == {"dsv.exe", "_internal/base_library.zip"}


def test_build_requires_an_asset(tmp_path):
    with pytest.raises(build_update.BuildError, match="至少"):
        build_update.build(
            version="0.2.0",
            notes="",
            published_at="",
            destructive=False,
            min_version="",
            private_key=_private_key(),
            out=tmp_path / "release",
            exe=None,
            with_source=False,
        )


def test_build_refuses_non_exe_payload(tmp_path):
    root = tmp_path / "LioVault"
    _source_tree(root)
    exe = tmp_path / "dsv.exe"
    exe.write_bytes(b"not a program")
    with pytest.raises(build_update.BuildError, match="Windows"):
        build_update.build(
            version="0.2.0",
            notes="",
            published_at="",
            destructive=False,
            min_version="",
            private_key=_private_key(),
            out=tmp_path / "release",
            exe=exe,
            source_root=root,
        )


def test_build_refuses_to_overwrite_without_force(tmp_path):
    root = tmp_path / "LioVault"
    _source_tree(root)
    out = tmp_path / "release"
    out.mkdir()
    (out / "old.txt").write_text("old", encoding="utf-8")
    with pytest.raises(build_update.BuildError, match="force"):
        build_update.build(
            version="0.2.0",
            notes="",
            published_at="",
            destructive=False,
            min_version="",
            private_key=_private_key(),
            out=out,
            exe=None,
            source_root=root,
        )
