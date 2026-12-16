"""观看层分片清单端点用例:``GET /api/games/<id>/view``。

覆盖:有分片时给出分片清单与库内相对路径、没有分片时退回完整索引、
分片属于别的代际时一律不认(不拿旧分片当新代际)、清单写坏时退回完整索引、
未安装 404、未注册 400、POST 405。

前端拿到的路径要能直接拼成 ``/lib/...``,所以这里连"路径是库内相对路径"也一起断言。
"""

import json

import pytest

from core.library import view_index
from host.maintenance import make_uninstall_fn
from host.server import LibraryHost
from tests.helpers import get, post


def _entry(key: str, kind: str) -> dict:
    """造一条最小索引条目(分片只需要 key/kind/group/tags/files)。

    Args:
        key: 条目 key。
        kind: 内容类别。

    Returns:
        dict: 条目字典。
    """
    return {
        "key": key,
        "kind": kind,
        "group": "grp",
        "tags": [],
        "files": [{"path": f"assets/{kind}/ab/{key}.png", "role": "texture"}],
    }


def _write_shards(root, game: str = "tskx", generation: str = "g0001", **kwargs) -> None:
    """按真实产物形态把分片写进代际目录。

    Args:
        root: 库根目录。
        game: 游戏 id。
        generation: 代际 id。
        **kwargs: 透传给 :func:`core.library.view_index.build_shards`(可覆盖
            ``generation`` 以造出"分片属于别的代际"的坏数据)。

    Returns:
        None
    """
    docs = view_index.build_shards(
        [_entry("c1", "chara"), _entry("v1", "voice")],
        game=game,
        generation=kwargs.pop("generation", generation),
        split_voice=True,
        **kwargs,
    )
    view_dir = root / game / view_index.VIEW_DIR
    view_dir.mkdir(parents=True, exist_ok=True)
    for relpath, payload in view_index.encode_shards(docs):
        target = root / game / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)


def _host(library_root, repo_root, **kwargs) -> LibraryHost:
    """起一个开放 ``/api`` 的服务(卸载回调只为让 ``/api`` 不被整体 404)。

    Args:
        library_root: 库根目录。
        repo_root: 仓库根。
        **kwargs: 透传给 :class:`~host.server.LibraryHost`。

    Returns:
        LibraryHost: 已启动的服务(调用方负责 ``stop()``)。
    """
    kwargs.setdefault("allowed_games", {"tskx", "aoharu"})
    kwargs.setdefault("uninstall_fn", make_uninstall_fn(library_root))
    host = LibraryHost(
        library_root, repo_root / "viewer", games_root=repo_root / "games", **kwargs
    )
    host.start()
    return host


@pytest.fixture
def view_host(tmp_library_with_g0001, repo_root):
    """已激活 ``tskx`` g0001 的库 + 开放 ``/api`` 的服务。

    Args:
        tmp_library_with_g0001: 已激活 g0001 的库根(默认没有分片)。
        repo_root: 仓库根。

    Yields:
        LibraryHost: 已启动的服务。
    """
    host = _host(tmp_library_with_g0001, repo_root)
    try:
        yield host
    finally:
        host.stop()


def test_split_manifest_lists_shards(view_host, tmp_library_with_g0001):
    """有分片时给出分片清单,路径是库内相对路径(前端自己拼 ``/lib``)。"""
    _write_shards(tmp_library_with_g0001)

    response = get(view_host, "/api/games/tskx/view")
    assert response.status == 200
    doc = json.loads(response.body)

    assert doc["schema"] == 1
    assert doc["game"] == "tskx"
    assert doc["generation"] == "g0001"
    assert doc["source"] == "split"
    assert doc["path"] == "derived/tskx"
    assert doc["indexPath"] == "derived/tskx/index.json"
    assert doc["counts"] == {"entries": 2, "kinds": {"chara": 1, "voice": 1}}
    assert doc["shards"] == [
        {"kind": "chara", "path": "derived/tskx/view/chara.json", "entries": 1},
        {"kind": "voice", "path": "derived/tskx/view/voice-v1.json", "entries": 1, "selector": "v1"},
    ]
    # 分片必须能按声明的路径从库里取到,否则前端拿到的是死链接。
    for shard in doc["shards"]:
        assert get(view_host, "/lib/" + shard["path"]).status == 200


def test_entry_state_adds_source_and_incomplete(view_host, tmp_library_with_g0001):
    """``?entryState=1`` 附带代际来源与不完整条目;默认不带,旧调用方不受影响。"""
    _write_shards(tmp_library_with_g0001)

    plain = json.loads(get(view_host, "/api/games/tskx/view").body)
    assert "sourceIdentity" not in plain
    assert "incomplete" not in plain

    doc = json.loads(get(view_host, "/api/games/tskx/view?entryState=1").body)
    assert doc["source"] == "split"
    assert doc["sourceIdentity"] == {"asset_version": "v1", "catalog_hash": "h"}
    assert doc["incomplete"] == []


def test_entry_state_lists_incomplete_entries(view_host, tmp_library_with_g0001):
    """不完整条目按 key 列出;观看层据此还原每条的 ``complete``。"""
    _write_shards(tmp_library_with_g0001)
    path = tmp_library_with_g0001 / "tskx" / "index" / "g0001.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    index["entries"][0]["complete"] = False
    path.write_text(json.dumps(index), encoding="utf-8")

    doc = json.loads(get(view_host, "/api/games/tskx/view?entryState=1").body)
    assert doc["incomplete"] == [index["entries"][0]["key"]]


def test_missing_shards_falls_back_to_full_index(view_host):
    """旧代际没有 ``view/``:回 ``source: full`` 并指向完整索引,不让页面白屏。"""
    response = get(view_host, "/api/games/tskx/view")
    assert response.status == 200
    doc = json.loads(response.body)

    assert doc["source"] == "full"
    assert doc["shards"] == []
    assert doc["counts"] == {"entries": 1, "kinds": {}}  # 取清单里的 entry_count
    assert doc["indexPath"] == "derived/tskx/index.json"


def test_stable_index_route_resolves_the_active_generation(view_host, tmp_library_with_g0001):
    """稳定索引地址返回清单当前指向的完整索引。"""
    generation_index = (
        tmp_library_with_g0001 / "tskx" / "index" / "g0001.json"
    )

    response = get(view_host, "/lib/derived/tskx/index.json")

    assert response.status == 200
    assert response.body == generation_index.read_bytes()


def test_stable_derived_route_reads_current_generation_data(
    view_host, tmp_library_with_g0001
):
    """稳定派生地址读取新布局中的当前代际派生文件。"""
    derived_path = (
        tmp_library_with_g0001
        / "tskx"
        / "derived"
        / "book.json"
    )
    derived_path.parent.mkdir(parents=True, exist_ok=True)
    payload = b'{"game":"tskx","generation":"g0001"}'
    derived_path.write_bytes(payload)

    response = get(view_host, "/lib/derived/tskx/book.json")

    assert response.status == 200
    assert response.body == payload


def test_stable_game_asset_route_resolves_the_active_generation_file(
    view_host, tmp_library_with_g0001
):
    """稳定游戏资源地址读取当前代际素材，不要求客户端知道代际目录。"""
    generation_root = tmp_library_with_g0001 / "tskx"
    index = json.loads((generation_root / "index" / "g0001.json").read_text(encoding="utf-8"))
    relative_path = index["entries"][0]["files"][0]["path"]
    asset_path = generation_root / relative_path

    response = get(view_host, "/lib/tskx/" + relative_path)

    assert response.status == 200
    assert response.body == asset_path.read_bytes()


def test_shards_from_another_generation_are_ignored(view_host, tmp_library_with_g0001):
    """分片清单写着别的代际:按它读会张冠李戴,必须退回完整索引。"""
    _write_shards(tmp_library_with_g0001, generation="g0000")

    response = get(view_host, "/api/games/tskx/view")
    doc = json.loads(response.body)
    assert doc["source"] == "full"
    assert doc["generation"] == "g0001"


def test_broken_shard_manifest_falls_back(view_host, tmp_library_with_g0001):
    """分片清单不是合法 JSON 时退回完整索引,而不是 500。"""
    path = tmp_library_with_g0001 / "tskx" / "view" / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{", encoding="utf-8")

    response = get(view_host, "/api/games/tskx/view")
    assert response.status == 200
    assert json.loads(response.body)["source"] == "full"


def test_uninstalled_game_is_404(view_host):
    """注册了但库里没装:404 并写明未安装(不是 200 + 空分片)。"""
    response = get(view_host, "/api/games/aoharu/view")
    assert response.status == 404
    assert "未安装" in response.body.decode("utf-8")


def test_unregistered_game_is_400(view_host):
    """不在注册表里的 id:400(先挡在拼路径之前)。"""
    response = get(view_host, "/api/games/nope/view")
    assert response.status == 400


def test_missing_generation_dir_is_404(view_host, tmp_library_with_g0001):
    """清单指向的代际目录不在(被手工删过):404,而不是装作有数据。"""
    import shutil

    shutil.rmtree(tmp_library_with_g0001 / "tskx")
    response = get(view_host, "/api/games/tskx/view")
    assert response.status == 404
    body = response.body.decode("utf-8")
    assert "资源目录不存在" in body
    assert "g0001" not in body
    assert "generations/" not in body


def test_post_is_405(view_host):
    """这个端点只读。"""
    response = post(view_host, "/api/games/tskx/view", {})
    assert response.status == 405
    assert response.headers.get("Allow") == "GET, HEAD"
