"""便携模式:标记文件、环境重定向与默认库位置。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core import paths


def _fake_exe(root: Path) -> Path:
    exe = root / "liovault.exe"
    exe.write_bytes(b"MZ")
    return exe


def test_portable_root_requires_marker(tmp_path):
    """没有 portable.txt 时不启用便携模式。"""
    exe = _fake_exe(tmp_path)

    assert paths.portable_root(exe, frozen=True) is None


def test_portable_root_returns_executable_directory(tmp_path):
    """标记文件与 exe 同目录时返回该目录。"""
    exe = _fake_exe(tmp_path)
    (tmp_path / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")

    assert paths.portable_root(exe, frozen=True) == tmp_path.resolve()


def test_portable_root_ignores_source_mode(tmp_path):
    """源码态即使有标记也不启用,避免仓库被当成便携包。"""
    exe = _fake_exe(tmp_path)
    (tmp_path / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")

    assert paths.portable_root(exe, frozen=False) is None


def test_apply_portable_environment_redirects_paths(tmp_path, monkeypatch):
    """便携模式把用户数据、存储根与可写根都改到 exe 目录。"""
    exe = _fake_exe(tmp_path)
    (tmp_path / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\real-user-data")
    monkeypatch.setenv(paths.WRITABLE_ROOT_ENV, r"C:\real-writable")

    root = paths.apply_portable_environment(exe, frozen=True)

    assert root == tmp_path.resolve()
    assert os.environ["LOCALAPPDATA"] == str(tmp_path / "user-data")
    assert os.environ[paths.WRITABLE_ROOT_ENV] == str(tmp_path)
    assert os.environ[paths.STORAGE_ROOT_ENV] == str(tmp_path)


def test_apply_portable_environment_leaves_normal_mode(tmp_path, monkeypatch):
    """没有标记时不改现有环境变量。"""
    exe = _fake_exe(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", r"C:\real-user-data")
    monkeypatch.delenv(paths.WRITABLE_ROOT_ENV, raising=False)
    monkeypatch.delenv(paths.STORAGE_ROOT_ENV, raising=False)

    assert paths.apply_portable_environment(exe, frozen=True) is None
    assert os.environ["LOCALAPPDATA"] == r"C:\real-user-data"
    assert paths.WRITABLE_ROOT_ENV not in os.environ
    assert paths.STORAGE_ROOT_ENV not in os.environ


@pytest.mark.skipif(os.name != "nt", reason="LOCALAPPDATA 只在 Windows 生效")
def test_default_library_follows_portable_user_data(tmp_path, monkeypatch):
    """启用后默认库落在 exe 同级,而不是本机真实库或 user-data。"""
    exe = _fake_exe(tmp_path)
    (tmp_path / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\real-user-data")
    monkeypatch.setenv(paths.WRITABLE_ROOT_ENV, r"C:\real-writable")

    paths.apply_portable_environment(exe, frozen=True)
    library = paths.default_library_path()

    assert library == tmp_path / "library-root"
    assert library.is_dir()
