"""程序版本比较与发行形态判定的单元测试。"""

from __future__ import annotations

import sys

import pytest

from core import version


def test_parse_version_accepts_common_forms():
    assert version.parse_version("0.1.0") == (0, 1, 0, "")
    assert version.parse_version("v12.34.56") == (12, 34, 56, "")
    assert version.parse_version("1.0.0-rc.1") == (1, 0, 0, "rc.1")


@pytest.mark.parametrize("bad", ["", "1.2", "1.2.3.4", "abc", "1.2.x", None])
def test_parse_version_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        version.parse_version(bad)


def test_compare_versions_orders_release_after_prerelease():
    assert version.compare_versions("0.1.0", "0.1.0") == 0
    assert version.compare_versions("0.1.0-rc.1", "0.1.0") == -1
    assert version.compare_versions("0.2.0", "0.10.0") == -1
    assert version.compare_versions("2.0.0", "1.99.99") == 1


def test_is_newer_only_for_strictly_higher_versions():
    assert version.is_newer("0.2.0", "0.1.9") is True
    assert version.is_newer("0.1.0", "0.1.0") is False
    assert version.is_newer("0.1.0-rc.1", "0.1.0") is False


def test_distribution_helpers_follow_frozen_marker(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert version.is_frozen() is False
    assert version.distribution_kind() == "source"
    assert version.executable_path() is None

    monkeypatch.setattr(sys, "_MEIPASS", "C:/tmp/extract", raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\LioVault\dsv.exe")
    assert version.is_frozen() is True
    assert version.distribution_kind() == "frozen"
    assert version.executable_path().name == "dsv.exe"


def test_frozen_layout_distinguishes_source_onefile_onedir(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "dsv.exe"))
    assert version.frozen_layout() == "source"

    # 单文件:MEIPASS 指向 Temp 解压目录,exe 旁没有 _internal。
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_MEI00001"), raising=False)
    assert version.frozen_layout() == "onefile"

    # 文件夹形态(PyInstaller 新版):MEIPASS 本身就是 _internal。
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "app" / "_internal"), raising=False)
    assert version.frozen_layout() == "onedir"

    # 文件夹形态(旧版 MEIPASS 指程序根、_internal 在 exe 旁)。
    (tmp_path / "_internal").mkdir()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert version.frozen_layout() == "onedir"
