"""存储位置 API（查询、迁移、接管与打开目录）。"""

from __future__ import annotations

from host.library_location import LibraryLocationError
from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult


def _service(ctx: ApiContext):
    """取得存储位置服务，并按原行为限制为本机操作。"""
    service = ctx.host.library_location
    if service is None:
        raise _ApiError(503, "本实例未装配存储位置服务")
    if not ctx.client_is_local():
        raise _ApiError(403, "存储位置只允许在本机操作")
    return service


def location(ctx: ApiContext) -> ApiResult:
    """返回当前库位置与可切换状态。"""
    return ApiResult(200, _service(ctx).location())


def job(ctx: ApiContext) -> ApiResult:
    """返回迁移/接管后台任务状态。"""
    return ApiResult(200, _service(ctx).job())


def migrate(ctx: ApiContext) -> ApiResult:
    """登记一次库迁移任务。"""
    service = _service(ctx)
    payload = ctx.read_json()
    try:
        return ApiResult(202, service.start_migrate(payload.get("target")))
    except LibraryLocationError as exc:
        raise _ApiError(exc.status, str(exc)) from None


def adopt(ctx: ApiContext) -> ApiResult:
    """登记一次库接管任务。"""
    service = _service(ctx)
    payload = ctx.read_json()
    try:
        return ApiResult(202, service.start_adopt(payload.get("path")))
    except LibraryLocationError as exc:
        raise _ApiError(exc.status, str(exc)) from None


def open_location(ctx: ApiContext) -> ApiResult:
    """在系统文件管理器中打开当前库。"""
    service = _service(ctx)
    ctx.drain_body()
    try:
        service.open_location()
    except LibraryLocationError as exc:
        raise _ApiError(exc.status, str(exc)) from None
    return ApiResult(200, {"ok": True})


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/library/**`` 路径分派，并保留服务与来源检查顺序。"""
    if ctx.host.library_location is None:
        raise _ApiError(503, "本实例未装配存储位置服务")
    if not ctx.client_is_local():
        raise _ApiError(403, "存储位置只允许在本机操作")
    segments = ctx.segments
    action = segments[2] if len(segments) > 2 else None
    method = ctx.method
    if action == "location" and len(segments) == 3:
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return location(ctx)
    if action == "job" and len(segments) == 3:
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return job(ctx)
    if action == "migrate" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return migrate(ctx)
    if action == "adopt" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return adopt(ctx)
    if action == "open" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return open_location(ctx)
    raise _ApiError(404, "未找到该路径")
