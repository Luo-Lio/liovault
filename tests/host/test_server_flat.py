"""活树路由、稳定索引别名与未知路径回归用例。"""

import json

from core.library.layout import active_index_path
from tests.helpers import get


def test_library_route_serves_asset_from_flat_tree(host, tmp_library_with_g0001):
    """游戏树下的素材地址返回原始字节。"""
    relative = "assets/bg/flat-test/scene.png"
    expected = b"\x89PNG\r\n\x1a\nflat-tree"
    path = tmp_library_with_g0001 / "tskx" / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(expected)

    response = get(host, f"/lib/tskx/{relative}")

    assert response.status == 200
    assert response.body == expected


def test_index_alias_returns_current_versioned_index(host, tmp_library_with_g0001):
    """稳定索引别名返回清单当前版本索引的正文，并标为 JSON。"""
    index_path = active_index_path(tmp_library_with_g0001, "tskx")

    response = get(host, "/lib/derived/tskx/index.json")

    assert response.status == 200
    assert response.body == index_path.read_bytes()
    assert response.headers["Content-Type"].startswith("application/json")
    assert json.loads(response.body)["generation"] == "g0001"


def test_derived_chara_table_reads_active_game_tree(host, tmp_library_with_g0001):
    """TSKX 自动名表从当前活树的 derived 目录读取。"""
    expected = b'{"schema":1,"game":"tskx","characters":[]}'
    path = tmp_library_with_g0001 / "tskx" / "derived" / "chara-table.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(expected)

    response = get(host, "/lib/derived/tskx/chara-table.json")

    assert response.status == 200
    assert response.body == expected


def test_versioned_index_uses_immutable_cache_headers(host):
    """游戏树内的版本化索引 URL 带不可变长缓存头。"""
    response = get(host, "/lib/tskx/index/g0001.json")

    assert response.status == 200
    assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"


def test_content_addressed_asset_uses_immutable_cache_headers(host, tmp_library_with_g0001):
    """内容寻址资产(assets/<kind>/<sha8>/…)可长缓存,预取才有意义。"""
    asset = tmp_library_with_g0001 / "tskx" / "assets" / "chara" / "abcd1234" / "x.png"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"png-bytes")
    mutable = tmp_library_with_g0001 / "tskx" / "assets" / "chara" / "not-a-sha" / "y.png"
    mutable.parent.mkdir(parents=True)
    mutable.write_bytes(b"png-bytes")

    cached = get(host, "/lib/tskx/assets/chara/abcd1234/x.png")
    uncached = get(host, "/lib/tskx/assets/chara/not-a-sha/y.png")

    assert cached.status == 200
    assert cached.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert uncached.status == 200
    assert uncached.headers["Cache-Control"] == "no-store"



def test_unknown_game_and_unknown_game_tree_segment_return_404(
    host, tmp_library_with_g0001
):
    """未知游戏与游戏树未公开段都不通过库路由。"""
    private_file = tmp_library_with_g0001 / "tskx" / "private" / "secret.bin"
    private_file.parent.mkdir(parents=True)
    private_file.write_bytes(b"secret")

    assert get(host, "/lib/unknown/assets/file.bin").status == 404
    assert get(host, "/lib/tskx/private/secret.bin").status == 404
