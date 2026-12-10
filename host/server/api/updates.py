"""程序更新与游戏更新 API。"""

from __future__ import annotations

from host.app_update import AppUpdateError
from host.game_update import GameUpdateError
from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult


def _app_update(ctx: ApiContext) -> ApiResult:
    """处理 ``/api/update/app`` 的状态与动作（只限本机）。"""
    service = ctx.host.app_update
    if service is None:
        raise _ApiError(503, "本实例未装配程序更新服务")
    if not ctx.client_is_local():
        raise _ApiError(403, "程序更新只允许在本机操作")
    segments = ctx.segments
    method = ctx.method
    if len(segments) == 3:
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return ApiResult(200, service.status())
    if len(segments) != 4:
        raise _ApiError(404, "未找到该路径")
    action = segments[3]
    if method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    if action == "check":
        ctx.drain_body()
        return ApiResult(200, service.check(force=True))
    if action == "download":
        ctx.drain_body()
        return ApiResult(200, service.download())
    payload = ctx.read_json()
    try:
        if action == "install":
            confirm = payload.get("confirm")
            if not isinstance(confirm, str):
                raise _ApiError(400, "confirm 必须是版本号")
            document = service.install(confirm)
            return ApiResult(202, {"ok": True, "state": document.get("state")})
        if action == "rollback":
            confirm = payload.get("confirm")
            if confirm != "rollback":
                raise _ApiError(400, "confirm 必须是 rollback")
            document = service.rollback(confirm)
            return ApiResult(202, {"ok": True, "state": document.get("state")})
    except AppUpdateError as exc:
        raise _ApiError(exc.status, str(exc)) from None
    raise _ApiError(404, "未找到该路径")


def _game_update(ctx: ApiContext) -> ApiResult:
    """处理 ``/api/update/games`` 的检查、应用与回滚。"""
    service = ctx.host.game_update
    if service is None:
        raise _ApiError(503, "本实例未装配游戏更新服务")
    segments = ctx.segments
    method = ctx.method
    if len(segments) == 3:
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        refresh = ctx.query.get("refresh", ["0"])[0] in ("1", "true", "yes")
        try:
            return ApiResult(200, service.check(force=refresh))
        except GameUpdateError as exc:
            raise _ApiError(exc.status, str(exc)) from None
    if len(segments) != 5:
        raise _ApiError(404, "未找到该路径")
    game = segments[3]
    action = segments[4]
    if game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    if method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    payload = ctx.read_json()
    if payload.get("confirm") != game:
        raise _ApiError(400, "confirm 必须是游戏 id 本身")
    try:
        if action == "apply":
            mode = payload.get("mode")
            if mode is not None and (not isinstance(mode, str) or not mode):
                raise _ApiError(400, "mode 必须是该游戏支持的更新范围")
            return ApiResult(202, {"id": service.apply(game, mode)})
        if action == "refresh-manifest":
            return ApiResult(202, {"id": service.refresh_manifest(game)})
        if action == "rollback":
            return ApiResult(200, service.rollback(game))
    except GameUpdateError as exc:
        raise _ApiError(exc.status, str(exc)) from None
    raise _ApiError(404, "未找到该路径")


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/update/**`` 路径分派到程序或游戏更新。"""
    segments = ctx.segments
    if len(segments) < 3:
        raise _ApiError(404, "未找到该路径")
    area = segments[2]
    if area == "app":
        return _app_update(ctx)
    if area == "games":
        return _game_update(ctx)
    raise _ApiError(404, "未找到该路径")
