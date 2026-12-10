"""卸载端点用例:``POST /api/games/<id>/uninstall``。

覆盖:正常卸载后的响应与磁盘事实、``confirm`` 必须回填游戏 id、未注册游戏 400、
已注册但未安装 409、GET 405、跨站写 403、未装配回调的两种拒绝(404/503),
以及卸载后 ``/stats.json`` 立刻变成"不可用"(首页占用不掉队)。
"""

import json

import pytest

from host import stats as stats_module
from host.maintenance import make_uninstall_fn
from host.server import LibraryHost
from tests.helpers import get, make_games_root, post


@pytest.fixture(autouse=True)
def _fresh_stats_cache(tmp_path, monkeypatch):
    """隔离统计缓存:临时库各不相同,且不写用户数据目录。"""
    monkeypatch.setattr(stats_module, "_index_cache", {})
    monkeypatch.setattr(stats_module, "_unique_cache", {})
    monkeypatch.setattr(stats_module, "_disk_cache", None)
    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path))


def _add_derived(root, game: str) -> None:
    """给某游戏放一份派生文档(用来验证它随卸载一起消失)。

    Args:
        root: 库根目录。
        game: 游戏 id。

    Returns:
        None
    """
    path = root / "derived" / game / "g0001"
    path.mkdir(parents=True, exist_ok=True)
    (path / "catalog.json").write_text("{}", encoding="utf-8")


def _manifest_ids(root) -> list[str]:
    """清单里登记的游戏 id。

    Args:
        root: 库根目录。

    Returns:
        list[str]: 游戏 id 列表。
    """
    doc = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return [item["id"] for item in doc["games"]]


def _host(library_root, repo_root, *, games_root=None, **kwargs) -> LibraryHost:
    """起一个带卸载回调的服务(未装配任务子系统)。

    Args:
        library_root: 库根目录。
        repo_root: 仓库根。
        games_root: 注册目录;``None`` 用仓库内的空挂载点。
        **kwargs: 透传给 :class:`~host.server.LibraryHost`(可覆盖回调)。

    Returns:
        LibraryHost: 已启动的服务(调用方负责 ``stop()``)。
    """
    kwargs.setdefault("allowed_games", {"tskx"})
    kwargs.setdefault("uninstall_fn", make_uninstall_fn(library_root))
    host = LibraryHost(
        library_root,
        repo_root / "viewer",
        games_root=games_root or repo_root / "games",
        **kwargs,
    )
    host.start()
    return host


@pytest.fixture
def uninstall_host(tmp_library_with_g0001, repo_root, tmp_path):
    """已激活 ``tskx`` g0001 的库 + 开放卸载的服务。

    Args:
        tmp_library_with_g0001: 已激活 g0001 的库根。
        repo_root: 仓库根。
        tmp_path: pytest 临时目录(放只含 ``game.json`` 的注册目录)。

    Yields:
        LibraryHost: 已启动的服务。
    """
    _add_derived(tmp_library_with_g0001, "tskx")
    host = _host(
        tmp_library_with_g0001, repo_root, games_root=make_games_root(tmp_path)
    )
    try:
        yield host
    finally:
        host.stop()


def test_uninstall_removes_data_and_entry(uninstall_host, tmp_library_with_g0001):
    """正常卸载:200、返回删掉的目录、磁盘与清单都干净。"""
    response = post(uninstall_host, "/api/games/tskx/uninstall", {"confirm": "tskx"})
    assert response.status == 200
    doc = json.loads(response.body)
    assert doc["game"] == "tskx"
    assert doc["generation"] == "g0001"
    assert doc["removed"] == ["tskx", "derived/tskx"]
    assert doc["failed"] == []
    assert doc["freedBytes"] > 0
    assert not (tmp_library_with_g0001 / "tskx").exists()
    assert not (tmp_library_with_g0001 / "derived" / "tskx").exists()
    assert _manifest_ids(tmp_library_with_g0001) == []


def test_confirm_must_echo_game_id(uninstall_host, tmp_library_with_g0001):
    """请求体缺 ``confirm`` 或回填别的 id:400,数据一个字节都不动。"""
    for body in ({}, {"confirm": "aoharu"}, {"confirm": ""}, {"confirm": True}):
        response = post(uninstall_host, "/api/games/tskx/uninstall", body)
        assert response.status == 400, body
    assert (tmp_library_with_g0001 / "tskx").is_dir()
    assert _manifest_ids(tmp_library_with_g0001) == ["tskx"]


def test_unregistered_game_is_400(uninstall_host, tmp_library_with_g0001):
    """不在注册表里的 id:400(先挡在路径拼装之前)。"""
    response = post(uninstall_host, "/api/games/aoharu/uninstall", {"confirm": "aoharu"})
    assert response.status == 400
    assert _manifest_ids(tmp_library_with_g0001) == ["tskx"]


def test_registered_but_not_installed_is_409(uninstall_host, tmp_library_with_g0001):
    """注册了但库里没装:409,原因写明未安装(不是 500)。"""
    uninstall_host.allowed_games = frozenset({"tskx", "aoharu"})
    response = post(uninstall_host, "/api/games/aoharu/uninstall", {"confirm": "aoharu"})
    assert response.status == 409
    assert "未安装" in response.body.decode("utf-8")
    assert _manifest_ids(tmp_library_with_g0001) == ["tskx"]


def test_get_is_405(uninstall_host):
    """卸载只接受 POST。"""
    response = get(uninstall_host, "/api/games/tskx/uninstall")
    assert response.status == 405
    assert response.headers.get("Allow") == "POST"


def test_cross_site_post_is_403(uninstall_host, tmp_library_with_g0001, hostile_server):
    """跨站 Origin 的卸载请求被拒,数据不动。"""
    response = post(
        uninstall_host,
        "/api/games/tskx/uninstall",
        {"confirm": "tskx"},
        origin=hostile_server.origin,
    )
    assert response.status == 403
    assert (tmp_library_with_g0001 / "tskx").is_dir()


def test_no_callback_means_no_api(tmp_library_with_g0001, repo_root):
    """既没装配任务、也没装配卸载:``/api/**`` 一律 404(fail-closed)。"""
    host = _host(tmp_library_with_g0001, repo_root, uninstall_fn=None)
    try:
        assert post(host, "/api/games/tskx/uninstall", {"confirm": "tskx"}).status == 404
    finally:
        host.stop()


def test_tasks_without_callback_is_503(tmp_library_with_g0001, repo_root):
    """装配了任务子系统但没给卸载回调:路径存在但能力未开放,503。"""
    host = _host(tmp_library_with_g0001, repo_root, uninstall_fn=None, tasks=object())
    try:
        assert post(host, "/api/games/tskx/uninstall", {"confirm": "tskx"}).status == 503
    finally:
        host.stop()


def test_stats_follow_the_uninstall(uninstall_host, tmp_library_with_g0001):
    """卸载后 ``/stats.json`` 立刻变成不可用:占用归零、完整性未知(首页不掉队)。"""
    before = json.loads(get(uninstall_host, "/stats.json").body)
    tskx_before = next(item for item in before["games"] if item["id"] == "tskx")
    assert tskx_before["available"] is True
    assert tskx_before["bytes"] > 0

    response = post(uninstall_host, "/api/games/tskx/uninstall", {"confirm": "tskx"})
    assert response.status == 200
    # 上一步的 /stats.json 已经把这些路径写进缓存,卸载时应该一并清掉。
    assert json.loads(response.body)["droppedCache"] >= 1

    after = json.loads(get(uninstall_host, "/stats.json").body)
    tskx_after = next(item for item in after["games"] if item["id"] == "tskx")
    assert tskx_after["available"] is False
    # 未安装要在统计里能认出来,卡片据此显示「未安装」而不是留白。
    assert tskx_after["installed"] is False
    assert tskx_after["bytes"] == 0
    assert tskx_after["complete"] is None
