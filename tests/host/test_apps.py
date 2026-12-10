"""应用列表与安装预检用例。

覆盖:下载清单估算、缓存估算与未知三档,预检所需空间,以及
``GET /api/apps`` 的字段与安装动作的状态码。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from collector.tasks import TaskManager, TaskState
from host import apps as apps_module
from host.apps import (
    HEADROOM_BYTES,
    InstallRefused,
    check_space,
    estimate_install,
    free_bytes,
    install_payload,
    list_apps,
    required_bytes,
    start_install,
)


def _write_index(path: Path, refs: list[list[dict]]) -> None:
    """写一份最小下载清单:``refs`` 是每个条目的 bundle 引用列表。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": 1,
        "game": "tskx",
        "source_asset_version": "v1",
        "entries": [
            {"key": f"Assets/Test/{index}.asset", "kind": "other", "bundle_refs": group}
            for index, group in enumerate(refs)
        ],
    }
    path.write_text(json.dumps(doc), encoding="utf-8")


def _bundle(name: str, size: int) -> dict:
    """构造一条 bundle 引用(只保留估算读取的字段)。"""
    return {"name": name, "url": f"https://cdn.invalid/{name}", "bytes": size, "sha256": ""}


@pytest.fixture
def cache_root(tmp_path, monkeypatch):
    """把默认缓存目录指到临时目录,并清空进程内估算记忆。"""
    root = tmp_path / "cache" / "tskx"
    root.mkdir(parents=True)
    monkeypatch.setattr(apps_module.paths, "default_cache_dir", lambda game: root)
    monkeypatch.setattr(apps_module, "_estimate_cache", {})
    return root


@pytest.fixture
def index_file(tmp_path, monkeypatch):
    """把默认下载清单指到临时文件路径(文件由用例自己写)。"""
    path = tmp_path / "index" / "tskx.download.json"
    monkeypatch.setattr(apps_module.paths, "default_index_path", lambda game: path)
    return path


def test_download_index_estimate_sums_distinct_bundles(index_file, cache_root):
    """同一 bundle 被多条条目引用时只算一次。"""
    _write_index(index_file, [
        [_bundle("a.bundle", 100), _bundle("b.bundle", 200)],
        [_bundle("a.bundle", 100), _bundle("c.bundle", 300)],
    ])
    assert estimate_install("tskx") == (600, "download-index")


def test_download_index_with_zero_sizes_uses_complete_cache(index_file, cache_root):
    """清单全 0 且缓存覆盖全部 bundle 时,改用缓存实测。"""
    _write_index(index_file, [[_bundle("a.bundle", 0), _bundle("b.bundle", 0)]])
    (cache_root / "a.bundle").write_bytes(b"x" * 321)
    (cache_root / "b.bundle").write_bytes(b"y" * 79)
    (cache_root / "b.bundle.meta").write_bytes(b"")
    assert estimate_install("tskx") == (400, "cache")


def test_download_index_partial_cache_is_not_complete_size(index_file, cache_root):
    """清单全 0 时,部分缓存不算完整体积。"""
    _write_index(index_file, [[_bundle("a.bundle", 0), _bundle("b.bundle", 0)]])
    (cache_root / "a.bundle").write_bytes(b"y" * 64)
    (cache_root / "b.bundle.meta").write_text("{}", encoding="utf-8")
    assert estimate_install("tskx") == (None, "unknown")


def test_estimate_is_unknown_without_index_or_cache(index_file, cache_root):
    """两样都没有时返回 unknown,界面显示「体积未知」,预检不拦。"""
    assert estimate_install("tskx") == (None, "unknown")
    assert required_bytes({"estimateBytes": None, "estimateSource": "unknown"}) is None


def test_cache_estimate_counts_nested_files_and_memoizes(cache_root, monkeypatch):
    """缓存估算覆盖子目录,且同一目录不重复遍历。"""
    (cache_root / "chunk").mkdir()
    (cache_root / "a.bundle").write_bytes(b"a" * 10)
    (cache_root / "chunk" / "b.bundle").write_bytes(b"b" * 20)
    calls: list[Path] = []
    original = apps_module._dir_bytes

    def counting(root: Path) -> int:
        calls.append(root)
        return original(root)

    monkeypatch.setattr(apps_module, "_dir_bytes", counting)
    assert estimate_install("tskx") == (30, "cache")
    assert estimate_install("tskx") == (30, "cache")
    assert len(calls) == 1


def test_cache_estimate_counts_hardlinked_file_once(cache_root):
    """硬链接是同一份数据:按 (dev, inode) 去重,不按目录项重复累加。"""
    source = cache_root / "a.bundle"
    source.write_bytes(b"h" * 64)
    try:
        os.link(source, cache_root / "a-copy.bundle")
    except (OSError, AttributeError, NotImplementedError):
        pytest.skip("当前文件系统不支持硬链接")

    assert apps_module._dir_bytes(cache_root) == 64
    assert estimate_install("tskx") == (64, "cache")


def test_cache_estimate_falls_back_to_game_cache_root(tmp_path, monkeypatch):
    """Aoharu 的取回工具不写 ``bundle/``:为空时量缓存根(实测其 library-appv110 布局)。"""
    cache_root = tmp_path / "cache" / "aoharu"
    library = cache_root / "library-appv110"
    library.mkdir(parents=True)
    (library / "gallery-data.js").write_bytes(b"g" * 7)
    monkeypatch.setattr(apps_module.paths, "default_cache_dir", lambda game: cache_root / "bundle")
    monkeypatch.setattr(apps_module, "_estimate_cache", {})
    assert estimate_install("aoharu") == (7, "cache")


def test_required_bytes_accounts_for_download_plus_library():
    """清单估算要下载再写一份活树,按两倍加余量;缓存估算按一倍。"""
    assert required_bytes({"estimateBytes": 1000, "estimateSource": "download-index"}) == (
        2000 + HEADROOM_BYTES
    )
    assert required_bytes({"estimateBytes": 1000, "estimateSource": "cache"}) == (
        1000 + HEADROOM_BYTES
    )


def test_check_space_refuses_with_507_and_message():
    """空间不足抛 507,消息里带需求与可用量。"""
    app = {"estimateBytes": 2 * 1000 ** 3, "estimateSource": "cache"}
    with pytest.raises(InstallRefused) as caught:
        check_space(app, 2 * 1000 ** 3)
    assert caught.value.status == 507
    assert "空间不足" in str(caught.value)
    check_space(app, 10 * 1000 ** 3)


def test_free_bytes_falls_back_to_existing_parent(tmp_path):
    """目标目录不存在时向上找已存在的父目录,而不是直接报 0。"""
    assert free_bytes(tmp_path / "missing" / "deeper") > 0


def test_install_payload_is_full_scope():
    """安装范围是全部内容、不限条数;质量层缺省由 validate_payload 补。"""
    assert install_payload("tskx") == {
        "game": "tskx",
        "action": "install",
        "limit": 0,
        "allow_version_change": True,
    }


def test_install_payload_opens_all_layers_for_strict_module():
    """DOTABYSS 要求首次全范围:质量层与资源层都必须放开,否则任务必然失败。"""
    module = SimpleNamespace(require_full_initial_scope=True)
    assert install_payload("dotabyss", module) == {
        "game": "dotabyss",
        "action": "install",
        "limit": 0,
        "allow_version_change": True,
        "quality": "all",
        "layer": "all",
    }


def test_list_apps_marks_installed_and_unknown_size(tmp_path, monkeypatch, cache_root):
    """列表合并注册表与清单:已安装带条目数,未安装的体积未知。"""
    games_root = tmp_path / "games"
    (games_root / "tskx").mkdir(parents=True)
    (games_root / "tskx" / "game.json").write_text(
        json.dumps({"schema": 1, "name": "星骑士"}), encoding="utf-8"
    )
    (games_root / "aoharu").mkdir()
    (games_root / "aoharu" / "game.json").write_text(
        json.dumps({"schema": 1, "name": "青春女友"}), encoding="utf-8"
    )
    library = tmp_path / "library"
    library.mkdir()
    (library / "manifest.json").write_text(
        json.dumps({
            "schema": 1,
            "tool_version": "0.0.1",
            "generated_at": "2026-11-11T00:00:00Z",
            "games": [{
                "id": "tskx", "generation": "g0007", "path": "tskx",
                "source_asset_version": "v1", "entry_count": 12, "complete": True,
                "index": "tskx/index/g0007.json",
            }],
        }),
        encoding="utf-8",
    )
    (cache_root / "a.bundle").write_bytes(b"z" * 5)
    monkeypatch.setattr(
        apps_module.paths, "default_index_path",
        lambda game: tmp_path / "index" / f"{game}.download.json",
    )

    doc = list_apps(library, games_root)

    assert doc["libraryRoot"] == str(library.resolve())
    assert doc["freeBytes"] > 0
    by_id = {item["id"]: item for item in doc["apps"]}
    assert by_id["tskx"]["name"] == "星骑士"
    assert by_id["tskx"]["installed"] is True
    assert by_id["tskx"]["generation"] == "g0007"
    assert by_id["tskx"]["entries"] == 12
    assert by_id["tskx"]["complete"] is True
    # 已安装的游戏不遍历缓存:估算字段固定为空。
    assert by_id["tskx"]["estimateBytes"] is None
    assert by_id["tskx"]["estimateSource"] == "unknown"
    assert by_id["aoharu"]["installed"] is False
    assert by_id["aoharu"]["generation"] is None
    assert by_id["aoharu"]["entries"] is None
    assert by_id["aoharu"]["estimateBytes"] == 5
    assert by_id["aoharu"]["estimateSource"] == "cache"
    # 未安装的游戏无需预置下载清单即可安装;缺少尺寸与缓存时体积未知。
    assert by_id["aoharu"]["installable"] is True
    assert by_id["aoharu"]["installableReason"] is None
    assert by_id["tskx"]["installable"] is False
    assert by_id["tskx"]["installableReason"] is None


def test_list_apps_treats_metadata_snapshot_as_not_installed(tmp_path, monkeypatch, cache_root):
    """目录快照：游戏页可打开，但应用列表仍按未安装给下载入口。"""
    games_root = tmp_path / "games"
    (games_root / "dotabyss").mkdir(parents=True)
    (games_root / "dotabyss" / "game.json").write_text(
        json.dumps({"schema": 1, "name": "像素深渊"}), encoding="utf-8"
    )
    library = tmp_path / "library"
    library.mkdir()
    (library / "manifest.json").write_text(
        json.dumps({
            "schema": 1,
            "tool_version": "0.0.1",
            "generated_at": "2026-12-09T00:00:00Z",
            "games": [{
                "id": "dotabyss", "generation": "g0022", "path": "dotabyss",
                "source_asset_version": "14834", "entry_count": 9613,
                "complete": False, "index": "dotabyss/index/g0022.json",
                "metadata": True,
            }],
        }),
        encoding="utf-8",
    )
    (cache_root / "a.bundle").write_bytes(b"z" * 5)
    monkeypatch.setattr(
        apps_module.paths, "default_index_path",
        lambda game: tmp_path / "index" / f"{game}.download.json",
    )

    app = list_apps(library, games_root)["apps"][0]

    assert app["metadata"] is True
    assert app["installed"] is False
    assert app["installable"] is True
    assert app["generation"] == "g0022"
    assert app["entries"] == 9613
    # 快照不算已装，体积估算照常走缓存。
    assert app["estimateBytes"] == 5


def test_list_apps_marks_installable_when_download_index_exists(tmp_path, index_file):
    """本机有下载清单且未安装 → installable,估算走清单。"""
    _write_index(index_file, [[_bundle("a.bundle", 123)]])
    games_root = tmp_path / "games"
    (games_root / "tskx").mkdir(parents=True)
    (games_root / "tskx" / "game.json").write_text(
        json.dumps({"schema": 1, "name": "星骑士"}), encoding="utf-8"
    )
    library = tmp_path / "library"
    library.mkdir()

    app = list_apps(library, games_root)["apps"][0]

    assert app["id"] == "tskx"
    assert app["installed"] is False
    assert app["installable"] is True
    assert app["installableReason"] is None
    assert app["estimateBytes"] == 123
    assert app["estimateSource"] == "download-index"


def _fake_host(tmp_path, *, installed: bool, tasks=None, task_game: str | None = None):
    """构造 start_install 需要的 host 替身(不碰网络与磁盘)。"""
    library = tmp_path / "library"
    library.mkdir(exist_ok=True)
    games_root = tmp_path / "games"
    (games_root / "tskx").mkdir(parents=True, exist_ok=True)
    (games_root / "tskx" / "game.json").write_text(
        json.dumps({"schema": 1, "name": "星骑士"}), encoding="utf-8"
    )
    if installed:
        (library / "manifest.json").write_text(
            json.dumps({
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-11-11T00:00:00Z",
                "games": [{
                    "id": "tskx", "generation": "g0001", "path": "tskx",
                    "source_asset_version": "v1", "entry_count": 1, "complete": True,
                    "index": "tskx/index/g0001.json",
                }],
            }),
            encoding="utf-8",
        )
    return SimpleNamespace(
        library_root=library,
        games_root=games_root,
        allowed_games=frozenset({"tskx"}),
        tasks=tasks if tasks is not None else TaskManager(
            lambda payload, on_progress, should_cancel: "g0002"
        ),
    )


def test_start_install_rejects_unknown_and_installed(tmp_path, monkeypatch, cache_root):
    """未知游戏 400;已安装 409(不把「添加」变成隐形全量重采)。"""
    host = _fake_host(tmp_path, installed=True)
    with pytest.raises(InstallRefused) as unknown:
        start_install(host, "nope")
    assert unknown.value.status == 400
    with pytest.raises(InstallRefused) as installed:
        start_install(host, "tskx")
    assert installed.value.status == 409


def test_start_install_starts_without_download_index(tmp_path, cache_root, index_file):
    """没有预置下载清单时仍可排队,由首次安装任务刷新清单。"""
    started: list[dict] = []

    class _Tasks:
        def list(self):
            return []

        def start(self, payload):
            started.append(payload)
            return "task-install"

    host = _fake_host(tmp_path, installed=False, tasks=_Tasks())

    assert not index_file.exists()
    assert start_install(host, "tskx") == "task-install"
    assert started[0]["action"] == "install"
    assert started[0]["allow_version_change"] is True


def test_start_install_refuses_when_space_is_short(tmp_path, monkeypatch, cache_root, index_file):
    """体积已知且可用空间不够 → 507,不创建任务。"""
    _write_index(index_file, [[_bundle("a.bundle", 4096)]])
    host = _fake_host(tmp_path, installed=False)
    monkeypatch.setattr(apps_module, "free_bytes", lambda path: 0)
    with pytest.raises(InstallRefused) as caught:
        start_install(host, "tskx")
    assert caught.value.status == 507
    assert host.tasks.list() == []


def test_start_install_refuses_when_same_game_is_running(tmp_path, cache_root, index_file):
    """同一游戏已有活任务 → 409,不再排一个必然撞锁的任务。"""
    _write_index(index_file, [[_bundle("a.bundle", 64)]])
    running = SimpleNamespace(game="tskx", state=TaskState.RUNNING)
    tasks = SimpleNamespace(list=lambda: [running], start=lambda payload: "t1")
    host = _fake_host(tmp_path, installed=False, tasks=tasks)
    with pytest.raises(InstallRefused) as caught:
        start_install(host, "tskx")
    assert caught.value.status == 409


def test_start_install_starts_full_scope_task(tmp_path, cache_root, index_file):
    """预检通过后用全部内容、不限条数的 payload 启动任务。"""
    _write_index(index_file, [[_bundle("a.bundle", 64)]])
    started: list[dict] = []

    class _Tasks:
        """记录 payload 的假任务管理器。"""

        def list(self):
            return []

        def start(self, payload):
            started.append(payload)
            return "task-1"

    host = _fake_host(tmp_path, installed=False, tasks=_Tasks())
    assert start_install(host, "tskx") == "task-1"
    assert started and started[0]["game"] == "tskx"
    assert started[0]["limit"] == 0
    assert started[0]["quality"] == "HighQuality"
    assert started[0]["layer"] == "general"


def test_start_install_uses_strict_module_scope(tmp_path, cache_root, index_file, monkeypatch):
    """严格模块(start_install 解析到 require_full_initial_scope)按全范围启动。"""
    _write_index(index_file, [[_bundle("a.bundle", 64)]])
    started: list[dict] = []

    class _Tasks:
        """记录 payload 的假任务管理器。"""

        def list(self):
            return []

        def start(self, payload):
            started.append(payload)
            return "task-2"

    monkeypatch.setattr(
        apps_module,
        "load_game_modules",
        lambda root: {"tskx": SimpleNamespace(require_full_initial_scope=True)},
    )
    host = _fake_host(tmp_path, installed=False, tasks=_Tasks())
    assert start_install(host, "tskx") == "task-2"
    assert started[0]["quality"] == "all"
    assert started[0]["layer"] == "all"
