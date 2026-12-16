"""游戏目录、应用安装、资源包导入与校验 API。"""

from __future__ import annotations

from core.library.uninstall import UninstallError
from host.apps import InstallRefused
from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult
from host.view import ViewNotFound, view_manifest


def games(ctx: ApiContext) -> ApiResult:
    """列出已注册游戏 id。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    return ApiResult(200, {"games": sorted(ctx.host.allowed_games)})


def uninstall(ctx: ApiContext) -> ApiResult:
    """卸载一座已安装游戏库。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    game = ctx.segments[2]
    if game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    if ctx.host.uninstall_fn is None:
        raise _ApiError(503, "本实例未开放卸载(uninstall_fn 未配置)")
    payload = ctx.read_json()
    if payload.get("confirm") != game:
        raise _ApiError(400, "confirm 必须是游戏 id 本身")
    try:
        return ApiResult(200, ctx.host.uninstall_fn(game))
    except UninstallError as exc:
        raise _ApiError(409, str(exc)) from None


def view(ctx: ApiContext) -> ApiResult:
    """返回观看层分片清单。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    game = ctx.segments[2]
    if game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    entry_state = ctx.query.get("entryState", [""])[-1] in ("1", "true")
    try:
        return ApiResult(200, view_manifest(ctx.host.library_root, game, entry_state=entry_state))
    except ViewNotFound as exc:
        raise _ApiError(404, str(exc)) from None


def apps(ctx: ApiContext) -> ApiResult:
    """返回应用列表（安装状态、体积与可用空间）。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    if ctx.host.apps_reader is None:
        raise _ApiError(503, "本实例未装配应用列表")
    return ApiResult(200, ctx.host.apps_reader())


def install(ctx: ApiContext) -> ApiResult:
    """为已注册游戏登记安装任务。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    game = ctx.segments[2]
    if game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    if ctx.host.install_fn is None:
        raise _ApiError(503, "本实例未开放安装(install_fn 未配置)")
    ctx.drain_body()
    try:
        task_id = ctx.host.install_fn(game)
    except InstallRefused as exc:
        raise _ApiError(exc.status, str(exc)) from None
    return ApiResult(202, {"id": task_id})


def import_scan(ctx: ApiContext) -> ApiResult:
    """扫描本机资源包并返回导入清单。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    if not ctx.client_is_local():
        raise _ApiError(403, "资源包扫描只允许在本机操作")
    payload = ctx.read_json()
    game = payload.get("game")
    package_path = payload.get("path")
    if not isinstance(game, str) or not game or game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    if not isinstance(package_path, str) or not package_path.strip():
        raise _ApiError(400, "path 必须是非空字符串")
    from core.registry import load_game_modules
    from tools.library_import import PackageError, scan_package

    module = load_game_modules(
        ctx.host.games_root, plugins=ctx.host.plugins
    ).get(game)
    if module is None:
        raise _ApiError(400, f"游戏 {game!r} 未注册")
    try:
        document = scan_package(
            ctx.host.library_root, game, package_path, module=module
        )
    except (PackageError, ValueError) as exc:
        raise _ApiError(400, str(exc)) from None
    return ApiResult(200, document)


def import_pick(ctx: ApiContext) -> ApiResult:
    """打开原生文件选择器，返回资源包路径。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    if not ctx.client_is_local():
        raise _ApiError(403, "选择资源包路径只允许在本机操作")
    payload = ctx.read_json()
    if set(payload) != {"kind"}:
        raise _ApiError(400, "请求体必须只包含 kind")
    kind = payload.get("kind")
    if kind not in ("zip", "directory"):
        raise _ApiError(400, "kind 必须是 zip 或 directory")
    if ctx.host.pick_path_fn is None:
        raise _ApiError(503, "本实例未装配原生路径选择器")
    try:
        selected_path = ctx.host.pick_path_fn(kind)
    except Exception as exc:
        message = str(exc).strip() or "路径选择器调用失败"
        raise _ApiError(503, f"无法打开路径选择器: {message}") from None
    if not isinstance(selected_path, str):
        raise _ApiError(503, "路径选择器未返回字符串路径")
    return ApiResult(200, {"ok": True, "path": selected_path})


def verify(ctx: ApiContext) -> ApiResult:
    """校验指定游戏的当前代际。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    payload = ctx.read_json()
    game = payload.get("game")
    if not isinstance(game, str) or not game or game not in ctx.host.allowed_games:
        raise _ApiError(400, "game 必须是已注册游戏 id")
    if ctx.host.verify_fn is None:
        raise _ApiError(503, "本实例未启用校验(verify_fn 未配置)")
    report = ctx.host.verify_fn(game)
    return ApiResult(200, {"ok": bool(report.ok), "failures": list(report.failures)})
