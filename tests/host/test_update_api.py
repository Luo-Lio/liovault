"""更新中心 HTTP 接口:状态、动作、本机限制与错误映射。"""

from __future__ import annotations

import json

import pytest

from collector.tasks import TaskManager
from host.app_update import AppUpdateError
from host.game_update import GameUpdateError
from host.server import LibraryHost
from tests.helpers import get, post


def _app_status(state="available", enabled=True):
    return {
        "schema": 1,
        "enabled": enabled,
        "repo": "example/repo" if enabled else "",
        "currentVersion": "0.1.0",
        "kind": "source",
        "installRoot": "E:/LioVault",
        "state": state,
        "checkedAt": "2026-11-13T00:00:00Z",
        "release": {
            "version": "0.2.0",
            "notes": "新增更新中心。",
            "publishedAt": "2026-11-13T00:00:00Z",
            "destructive": False,
            "minVersion": "0.1.0",
            "assetName": "liovault-source.zip",
            "bytes": 1234,
            "pageUrl": "https://github.com/example/repo/releases/tag/v0.2.0",
        },
        "download": {"state": "downloaded", "done": 1234, "total": 1234, "error": None},
        "backup": None,
        "lastResult": None,
        "error": None,
    }


class _FakeAppUpdate:
    def __init__(self):
        self.calls = []

    def status(self):
        return _app_status()

    def check(self, force=False):
        self.calls.append(("check", force))
        return _app_status()

    def download(self):
        self.calls.append(("download", None))
        return _app_status(state="downloading")

    def install(self, confirm):
        self.calls.append(("install", confirm))
        if confirm != "0.2.0":
            raise AppUpdateError(400, "confirm 必须是更新清单里的版本号")
        return _app_status(state="installing")

    def rollback(self, confirm):
        self.calls.append(("rollback", confirm))
        if confirm != "rollback":
            raise AppUpdateError(400, "confirm 必须是 rollback")
        return _app_status(state="installing")


class _FakeGameUpdate:
    def __init__(self):
        self.calls = []

    def check(self, force=False):
        self.calls.append(("check", force))
        return {
            "games": [
                {
                    "id": "tskx",
                    "name": "星骑士",
                    "installed": True,
                    "state": "available",
                    "currentVersion": "aaaa",
                    "latestVersion": "bbbb",
                    "title": "有更新",
                    "notes": "会保留上一代。",
                    "destructive": False,
                    "applyable": True,
                    "reason": None,
                    "checkedAt": "2026-11-13T00:00:00Z",
                }
            ],
            "checkedAt": "2026-11-13T00:00:00Z",
        }

    def apply(self, game, mode=None):
        # 与真实服务一致：省略 mode 时取该游戏的首个更新范围。
        self.calls.append(("apply", game, mode or "light"))
        if game != "tskx":
            raise GameUpdateError(400, "未注册游戏")
        return "task-1"

    def refresh_manifest(self, game):
        self.calls.append(("refresh_manifest", game))
        if game != "tskx":
            raise GameUpdateError(409, "该游戏不使用下载清单")
        return "task-manifest-1"

    def rollback(self, game):
        self.calls.append(("rollback", game))
        return {
            "ok": True,
            "id": game,
            "generation": "g0001",
            "previousGeneration": "g0002",
            "entryCount": 1,
        }


def _stub_runner(payload, on_progress, should_cancel):
    return "g0042"


@pytest.fixture
def update_host(tmp_path, repo_root):
    app = _FakeAppUpdate()
    game = _FakeGameUpdate()
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner),
        allowed_games={"tskx"},
        app_update=app,
        game_update=game,
    )
    host.start()
    try:
        yield host, app, game
    finally:
        host.stop()


def test_app_update_status_and_actions(update_host):
    host, app, _game = update_host
    response = get(host, "/api/update/app")
    assert response.status == 200
    assert json.loads(response.body)["release"]["version"] == "0.2.0"

    assert post(host, "/api/update/app/check", {}).status == 200
    assert app.calls[-1] == ("check", True)

    assert post(host, "/api/update/app/download", {}).status == 200
    assert app.calls[-1] == ("download", None)

    assert post(host, "/api/update/app/install", {"confirm": "0.1.0"}).status == 400
    response = post(host, "/api/update/app/install", {"confirm": "0.2.0"})
    assert response.status == 202
    assert json.loads(response.body)["state"] == "installing"

    assert post(host, "/api/update/app/rollback", {"confirm": "rollback"}).status == 202


def test_app_update_rejects_lan_clients(update_host, monkeypatch):
    host, app, game = update_host
    monkeypatch.setattr(
        "host.server._RequestHandler._client_is_local", lambda self: False
    )
    # 未认证的局域网请求仍在认证门被挡下,不泄露更新路由。
    assert get(host, "/api/update/app").status == 401
    assert app.calls == []

    # 已认证非本机只能查看资源,程序与游戏更新都返回统一拒绝。
    monkeypatch.setattr(
        "host.server._RequestHandler._request_authenticated", lambda self: True
    )
    assert get(host, "/api/update/app").status == 403
    assert post(host, "/api/update/app/check", {}).status == 403
    assert get(host, "/api/update/games").status == 403
    assert post(host, "/api/update/games/tskx/apply", {"confirm": "tskx"}).status == 403
    assert app.calls == []
    assert game.calls == []


def test_game_update_check_apply_and_rollback(update_host):
    host, _app, game = update_host
    response = get(host, "/api/update/games?refresh=1")
    assert response.status == 200
    assert json.loads(response.body)["games"][0]["applyable"] is True
    assert game.calls[-1] == ("check", True)

    assert post(host, "/api/update/games/tskx/apply", {"confirm": "other"}).status == 400
    response = post(host, "/api/update/games/tskx/apply", {"confirm": "tskx"})
    assert response.status == 202
    assert json.loads(response.body) == {"id": "task-1"}
    assert game.calls[-1] == ("apply", "tskx", "light")

    assert post(
        host, "/api/update/games/tskx/apply", {"confirm": "tskx", "mode": "full"}
    ).status == 202
    assert game.calls[-1] == ("apply", "tskx", "full")

    response = post(
        host,
        "/api/update/games/tskx/refresh-manifest",
        {"confirm": "tskx"},
    )
    assert response.status == 202
    assert json.loads(response.body) == {"id": "task-manifest-1"}
    assert game.calls[-1] == ("refresh_manifest", "tskx")

    response = post(host, "/api/update/games/tskx/rollback", {"confirm": "tskx"})
    assert response.status == 200
    assert json.loads(response.body)["generation"] == "g0001"


def test_update_error_statuses_are_preserved(update_host, monkeypatch):
    host, _app, game = update_host

    def boom(game_id):
        raise GameUpdateError(409, "没有可回滚的上一版")

    monkeypatch.setattr(game, "rollback", boom)
    response = post(host, "/api/update/games/tskx/rollback", {"confirm": "tskx"})
    assert response.status == 409
    assert "没有可回滚" in response.body.decode("utf-8")

    def manifest_boom(game_id):
        raise GameUpdateError(409, "下载清单刷新冲突")

    monkeypatch.setattr(game, "refresh_manifest", manifest_boom)
    response = post(
        host,
        "/api/update/games/tskx/refresh-manifest",
        {"confirm": "tskx"},
    )
    assert response.status == 409
    assert "下载清单刷新冲突" in response.body.decode("utf-8")


def test_update_routes_require_registered_game(update_host):
    host, _app, _game = update_host
    response = post(host, "/api/update/games/nope/apply", {"confirm": "nope"})
    assert response.status == 400
    response = get(host, "/api/update/nope")
    assert response.status == 404
