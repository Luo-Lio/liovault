"""默认可写数据根(``DSV_DATA_ROOT``)的单元用例与测试隔离回归。

背景(2026-11-11 实测):源码态 ``_writable_root()`` 返回仓库根,``collect(...)``
省略 ``report_path`` 时会把真实 ``data/reports/tskx/coverage.json`` 覆盖成空报告。
本文件钉死环境变量的改写行为,并证明测试套件走默认路径时只写临时目录。
"""

import json
import os
from pathlib import Path

import pytest

from collector import paths
from collector.paths import (
    default_cache_dir,
    default_catalog_cache_root,
    default_gap_report_path,
    default_index_path,
    default_report_path,
)
from collector.pipeline import Scope, collect
from tests.conftest import download_doc


class _OfflineOpener:
    """把任何请求判为离线的 opener 替身(空范围采集不会真的取包)。"""

    def open(self, request, timeout=None):
        """恒定抛错,保证用例不发起网络请求。

        Args:
            request: 请求对象(未使用)。
            timeout: 超时秒数(未使用)。

        Raises:
            OSError: 恒定抛出,消息为 "offline"。
        """
        raise OSError("offline")


def _isolated_root() -> Path:
    """返回 autouse 夹具当前设置的可写数据根。

    Returns:
        Path: ``DSV_DATA_ROOT`` 的值(测试期间恒为临时目录)。
    """
    return Path(os.environ["DSV_DATA_ROOT"])


def test_writable_root_prefers_env_override(tmp_path, monkeypatch):
    """``DSV_DATA_ROOT`` 非空时直接作为可写根,不再看发布目录位置。"""
    root = tmp_path / "custom-root"
    monkeypatch.setenv("DSV_DATA_ROOT", str(root))
    assert paths._writable_root() == root


def test_storage_root_env_precedes_data_root(tmp_path, monkeypatch):
    """``DSV_STORAGE_ROOT`` 环境变量优先于旧的 ``DSV_DATA_ROOT``。"""
    storage = tmp_path / "storage"
    data_root = tmp_path / "data-root"
    monkeypatch.setenv(paths.STORAGE_ROOT_ENV, str(storage))
    monkeypatch.setenv(paths.WRITABLE_ROOT_ENV, str(data_root))

    assert paths.storage_root() == storage
    assert paths._writable_root() == storage


def test_storage_root_process_override_precedes_data_root_and_clears(tmp_path, monkeypatch):
    """进程内存储根覆盖旧数据根,清空后回落到 ``DSV_DATA_ROOT``。"""
    storage = tmp_path / "storage"
    data_root = tmp_path / "data-root"
    monkeypatch.setenv(paths.WRITABLE_ROOT_ENV, str(data_root))

    assert paths.set_storage_root(storage) == storage
    assert paths.storage_root() == storage
    assert paths._writable_root() == storage

    assert paths.set_storage_root(None) is None
    assert paths.storage_root() is None
    assert paths._writable_root() == data_root


@pytest.mark.skipif(paths._is_frozen(), reason="源码态才以发布目录同级为默认可写根")
@pytest.mark.parametrize("value", ["", "   "])
def test_writable_root_ignores_blank_env(monkeypatch, value):
    """空串与纯空白不构成改写,回落到既有源码态默认根。"""
    monkeypatch.setenv("DSV_DATA_ROOT", value)
    assert paths._writable_root() == paths.resource_root().parent


@pytest.mark.skipif(paths._is_frozen(), reason="源码态才以发布目录同级为默认可写根")
def test_writable_root_falls_back_when_env_unset(monkeypatch):
    """变量未设置时行为与改动前一致(发布目录的同级工作区根)。"""
    monkeypatch.delenv("DSV_DATA_ROOT", raising=False)
    assert paths._writable_root() == paths.resource_root().parent


def test_default_paths_are_all_built_from_env_root(tmp_path, monkeypatch):
    """五个默认路径(清单、bundle 缓存、清单缓存、两份报告)都跟着改写后的根走。"""
    root = tmp_path / "root"
    monkeypatch.setenv("DSV_DATA_ROOT", str(root))
    assert default_index_path("tskx") == root / "data" / "index" / "tskx" / "tskx.download.json"
    assert default_cache_dir("tskx") == root / "data" / "cache" / "tskx" / "bundle"
    assert default_catalog_cache_root("tskx") == root / "data" / "cache" / "tskx"
    assert default_report_path("tskx") == root / "data" / "reports" / "tskx" / "coverage.json"
    assert (
        default_gap_report_path("tskx")
        == root / "data" / "reports" / "tskx" / "gap-attribution.json"
    )


def test_autouse_isolation_moves_default_report_off_the_workspace():
    """autouse 隔离生效:默认覆盖报告落在临时根,不在发布目录同级。"""
    root = _isolated_root()
    report = default_report_path("tskx")
    assert report == root / "data" / "reports" / "tskx" / "coverage.json"
    assert root != paths.resource_root().parent
    assert paths.resource_root().parent not in report.parents


def test_collect_without_report_path_writes_only_inside_isolated_root(tmp_path):
    """回归:省略 ``report_path`` 的采集只写临时根,真实 coverage.json 不被触碰。"""
    report = default_report_path("tskx")
    real_report = paths.resource_root().parent / "data" / "reports" / "tskx" / "coverage.json"

    def _snapshot(path: Path):
        """返回文件的时间戳与大小;文件不存在时返回 ``None``。

        Args:
            path: 待观察的文件路径。

        Returns:
            tuple[int, int] | None: ``(st_mtime_ns, st_size)`` 或 ``None``。
        """
        return (path.stat().st_mtime_ns, path.stat().st_size) if path.is_file() else None

    before = _snapshot(real_report)

    lib = tmp_path / "library-root"
    lib.mkdir()
    index = tmp_path / "tskx.download.json"
    index.write_text(json.dumps(download_doc(), ensure_ascii=False), encoding="utf-8")

    # 空范围(limit=-1)不选任何条目,也就不会读包或联网,但仍会写覆盖报告。
    collect(lib, "tskx", Scope(limit=-1), "https://example.invalid/",
            tmp_path / "cache", index, opener=_OfflineOpener())

    assert report.is_file()
    assert report == _isolated_root() / "data" / "reports" / "tskx" / "coverage.json"
    assert _snapshot(real_report) == before
