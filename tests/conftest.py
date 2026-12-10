"""共享测试夹具:发布代码根、本机采集缓存根与「绝不联网」的假 opener。"""

import json
import pathlib
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from core.library import schema
from core.library.writer import GenerationWriter

# 本文件位于 <publish-root>/tests/conftest.py,故发布根 = 上推两级,
# Git 工作区根再向上一级;本机数据必须与 LioVault 同级。
REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent


#: 依赖工作区 ``data/`` 真实缓存的夹具。CI 用
#: ``-m "not needs_cache and not network"`` 排除这些用例;本地缺缓存时由夹具
#: 自己 skip,避免干净 clone 直接失败。
_CACHE_FIXTURES = frozenset({
    "offline_deps",
    "offline_deps_with_picturebook",
})


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """把使用本机真实缓存的用例自动标成 ``needs_cache``。"""
    for item in items:
        if _CACHE_FIXTURES.intersection(item.fixturenames):
            item.add_marker(pytest.mark.needs_cache)


class OfflineHandler(urllib.request.BaseHandler):
    """把所有 HTTP(S) 请求直接判为离线的处理器。

    ``handler_order = 0`` 使其排在默认 ``HTTPHandler``/``HTTPSHandler``(500)之前,
    保证请求**不会**走到真实网络栈(见 urllib.request.OpenerDirector._call_chain
    按 handler_order 排序的调用链)。
    """

    handler_order = 0

    def http_open(self, req: urllib.request.Request):
        """拒绝 http 请求。

        Args:
            req: 待发起的请求对象(未使用,仅为匹配调用链签名)。

        Raises:
            urllib.error.URLError: 恒定抛出,消息为 "offline"。
        """
        raise urllib.error.URLError("offline")

    def https_open(self, req: urllib.request.Request):
        """拒绝 https 请求。

        Args:
            req: 待发起的请求对象(未使用,仅为匹配调用链签名)。

        Raises:
            urllib.error.URLError: 恒定抛出,消息为 "offline"。
        """
        raise urllib.error.URLError("offline")


@pytest.fixture(autouse=True)
def isolated_stats_cache(tmp_path_factory, monkeypatch):
    """把 ``/stats.json`` 的磁盘缓存指到临时目录。

    统计模块会把扫描结果写进用户数据目录;测试里必须隔离,否则临时库路径会
    混进真实缓存,下一次真实请求还要按目录存在性清理一遍。
    """
    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path_factory.mktemp("stats-cache")))
    from host import stats as stats_module

    monkeypatch.setattr(stats_module, "_disk_cache", None)
    monkeypatch.setattr(stats_module, "_unique_cache", {})


@pytest.fixture(autouse=True)
def isolated_storage_root(monkeypatch):
    """清除存储根的环境变量与进程内覆盖,避免测试之间串味。"""
    monkeypatch.delenv("DSV_STORAGE_ROOT", raising=False)
    from core import paths

    paths.set_storage_root(None)
    try:
        yield
    finally:
        paths.set_storage_root(None)


@pytest.fixture(autouse=True)
def isolated_data_root(tmp_path_factory, monkeypatch):
    """把采集器默认可写数据根指到临时目录。

    默认清单、缓存与报告路径都由 ``collector.paths._writable_root()`` 拼出;源码态
    该函数返回仓库根,不隔离就会把真实 ``data/reports/tskx/coverage.json`` 覆盖成
    空报告。这里统一重定向到本用例专属临时目录,任何走默认路径的调用都只写临时区。
    """
    monkeypatch.setenv("DSV_DATA_ROOT", str(tmp_path_factory.mktemp("data-root")))


@pytest.fixture
def repo_root() -> pathlib.Path:
    """返回发布代码根目录(由本文件位置向上推两级)。

    Returns:
        pathlib.Path: ``LioVault/`` 的绝对路径。
    """
    return REPO_ROOT


@pytest.fixture
def cache_root(repo_root: pathlib.Path) -> pathlib.Path:
    """返回本机采集缓存根目录。

    Args:
        repo_root: 仓库根目录夹具。

    Returns:
        pathlib.Path: TSKX 的采集缓存根 ``<repo_root.parent>/data/cache/tskx``
        (不保证目录已存在)。
    """
    return repo_root.parent / "data" / "cache" / "tskx"


@pytest.fixture
def offline_opener() -> urllib.request.OpenerDirector:
    """返回一个不发起真实连接的 opener:任何 HTTP(S) 请求直接抛 ``URLError``。

    Returns:
        urllib.request.OpenerDirector: 已装配 :class:`OfflineHandler` 的 opener。
    """
    return urllib.request.build_opener(OfflineHandler())


# --- 库根、来源标记与「离线 collect」参数 ---------------------------------------
#
# 设计要点:这些夹具**不联网**。``offline_deps`` 指向的下载清单只列一个
# **必命中本机缓存**的 bundle(与 tests/collector/test_pipeline.py 的离线用量同源),
# 因此 ``collect`` 全程只读缓存、不发起任何请求。

#: 实测可用的一对(bundle 与其中的资源键),缓存里必然存在。
KNOWN_BUNDLE = "a59fd3ab5360513b101628067483d8b8.bundle"
KNOWN_KEY = "Assets/AssetBundles/Stills/st_1001001/st_1001001.png"
KNOWN_GROUP = "st_1001001"


def download_doc(
    version: str = "v1",
    bundle: str = KNOWN_BUNDLE,
    key: str = KNOWN_KEY,
    group: str = KNOWN_GROUP,
    kind: str = "chara",
    role: str = "texture",
) -> dict:
    """构造一份最小下载清单文档(与采集器期望的字段形状一致)。

    Args:
        version: 清单声明的资源版本(``source_asset_version``)。
        bundle: bundle 文件名(需能在缓存目录中命中)。
        key: 资源 location key。
        group: 资源组名(``Scope.groups`` 按它筛选)。
        kind: 资源类别(必须是 :data:`core.library.schema.KINDS` 之一)。
        role: 文件角色。

    Returns:
        dict: 可直接 ``json.dumps`` 落盘的清单文档。
    """
    return {
        "schema": 1,
        "game": "tskx",
        "source_asset_version": version,
        "catalog_hash": "h",
        "entries": [
            {
                "key": key,
                "kind": kind,
                "section": "stills",
                "group": group,
                "role": role,
                "tags": [],
                "bundle_refs": [{"name": bundle, "url": "u", "bytes": 0, "sha256": ""}],
                "depends_on": [],
            }
        ],
    }


@pytest.fixture
def source_ref() -> schema.SourceRef:
    """返回一个最小可用的代际来源标记。

    Returns:
        schema.SourceRef: ``asset_version="v1"``、``catalog_hash="0" * 32``。
    """
    return schema.SourceRef("v1", "0" * 32)


@pytest.fixture
def tmp_library(tmp_path: pathlib.Path) -> pathlib.Path:
    """返回一个**空库根**(目录已建,但没有 ``manifest.json``)。

    Args:
        tmp_path: pytest 的临时目录。

    Returns:
        pathlib.Path: ``<tmp_path>/library-root``。
    """
    root = tmp_path / "library-root"
    root.mkdir()
    return root


@pytest.fixture
def tmp_library_with_g0001(tmp_path: pathlib.Path) -> pathlib.Path:
    """返回一个**已激活 g0001** 的库根(含 1 条已下载条目)。

    用于「取消不得破坏旧代际」「同版本增量合并」一类用例:它们需要一个已经
    可用、且能被 ``verify_generation`` 校验通过的基线代际。

    Args:
        tmp_path: pytest 的临时目录。

    Returns:
        pathlib.Path: 库根;其中 ``manifest.json`` 指向 ``tskx`` 的 ``g0001``。
    """
    root = tmp_path / "library-root"
    root.mkdir()
    writer = GenerationWriter(root, "tskx", "g0001")
    # 内容取真实 PNG 魔数,避免用例对文件类型做额外假设。
    lib_file = writer.add_file("bg", "texture", "probe.png", b"\x89PNG\r\n\x1a\n")
    entry = schema.IndexEntry(
        KNOWN_KEY, "bg", KNOWN_GROUP, [], [lib_file], [], [], True, {}, []
    )
    writer.write_index(schema.SourceRef("v1", "h"), [entry])
    writer.verify_staging()
    writer.publish()
    return root


def _offline_game_module() -> SimpleNamespace:
    """构造采集管线测试用的最小游戏模块。

    Returns:
        SimpleNamespace: 只实现 ``classify`` 的假模块；``classify`` 返回 ``None``，
        表示沿用下载清单里的 ``kind``。其他可选能力由 ``getattr`` 缺省处理。

    复杂度:
        时间/空间 O(1)。
    """
    return SimpleNamespace(classify=lambda key: None)


@pytest.fixture
def offline_deps(
    tmp_path: pathlib.Path,
    cache_root: pathlib.Path,
    offline_opener: urllib.request.OpenerDirector,
) -> dict:
    """返回 ``collect(...)`` 的离线依赖参数(供 ``**offline_deps`` 展开)。

    清单只列 :data:`KNOWN_GROUP` 一个组;``Scope(groups=[KNOWN_GROUP])`` 才会选中它。
    ``cache_dir`` 指向真实缓存,故用例需要真缓存 —— 缓存缺失时由用例自行 skip。
    模块用只实现 ``classify`` 的假对象：内置游戏移除后，采集管线测试不再依赖
    任何随程序分发的游戏包。

    Args:
        tmp_path: pytest 的临时目录。
        cache_root: 本机采集缓存根。
        offline_opener: 恒抛 ``URLError`` 的 opener。

    Returns:
        dict: 键为 ``opener`` / ``cache_dir`` / ``index_path`` / ``report_path`` / ``module``。
    """
    if not (cache_root / "bundle" / KNOWN_BUNDLE).is_file():
        pytest.skip("本机缓存缺少 bundle:" + KNOWN_BUNDLE)
    index_path = tmp_path / "tskx.download.json"
    index_path.write_text(
        json.dumps(download_doc(), ensure_ascii=False), encoding="utf-8"
    )
    return {
        "opener": offline_opener,
        "cache_dir": cache_root / "bundle",
        "index_path": index_path,
        "report_path": tmp_path / "coverage.json",
        "module": _offline_game_module(),
    }


@pytest.fixture
def tmp_library_published(tmp_library: pathlib.Path, source_ref: schema.SourceRef) -> pathlib.Path:
    """创建含扩展且已提交的活树，供提交后校验使用。

    Args:
        tmp_library: 空库根。
        source_ref: 测试来源身份。

    Returns:
        pathlib.Path: 含 g0001 的库根，manifest 指向其版本化索引。

    Raises:
        OSError: 写入或发布失败。
        AssertionError: 暂存校验失败。

    复杂度:
        时间空间 O(索引与扩展大小)。
    """
    writer = GenerationWriter(tmp_library, "tskx", "g0001")
    writer.add_viewer_ext("tskx-ui.json", b'{"schema":1}')
    writer.write_index(source_ref, [writer.viewer_ext_entry()])
    assert writer.verify_staging().ok
    writer.publish()
    return tmp_library


@pytest.fixture(autouse=True)
def isolated_cli_settings(monkeypatch):
    """让 CLI 测试不读取本机真实 settings.json。"""
    from host.settings import Settings

    monkeypatch.setattr("collector.cli.load_settings", lambda: Settings())
