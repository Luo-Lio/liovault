"""动态游戏页别名与静态路由辅助用例。"""

from host.routes import game_page_redirects, is_page_path
from host.server import LibraryHost
from tests.helpers import get


def test_game_page_redirects_build_three_entries_per_game():
    assert game_page_redirects({"newgame"}) == {
        "/newgame": "/app/games/newgame/index.html",
        "/newgame/": "/app/games/newgame/index.html",
        "/newgame.html": "/app/games/newgame/index.html",
    }


def test_is_page_path_tracks_allowed_game_aliases_and_targets():
    assert is_page_path("/newgame", {"newgame"})
    assert is_page_path("/app/games/newgame/index.html", {"newgame"})
    assert not is_page_path("/other", {"newgame"})


def test_dynamic_game_page_alias_serves_only_allowed_viewer_files(tmp_path, repo_root):
    viewer_root = tmp_path / "viewer"
    allowed_page = viewer_root / "app" / "games" / "newgame" / "index.html"
    denied_page = viewer_root / "app" / "games" / "other" / "index.html"
    allowed_page.parent.mkdir(parents=True)
    denied_page.parent.mkdir(parents=True)
    allowed_page.write_text("<main>new game</main>", encoding="utf-8")
    denied_page.write_text("<main>other game</main>", encoding="utf-8")
    server = LibraryHost(
        tmp_path / "library",
        viewer_root,
        games_root=repo_root / "games",
        allowed_games={"newgame"},
    )
    server.start()
    try:
        alias = get(server, "/newgame")
        assert alias.status == 302
        assert alias.headers["Location"] == "/app/games/newgame/index.html"

        page = get(server, "/app/games/newgame/index.html")
        assert page.status == 200
        assert page.body == b"<main>new game</main>"
        assert get(server, "/app/games/other/index.html").status == 404
    finally:
        server.stop()
