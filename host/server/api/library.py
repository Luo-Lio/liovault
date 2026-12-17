"""存储位置 API（查询、迁移、接管与打开目录）。"""

from __future__ import annotations

from host.library_cleanup import LibraryCleanupError
from host.library_location import LibraryLocationError
from host.repair import RepairError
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


def storage_migrate(ctx: ApiContext) -> ApiResult:
    """登记一次存储根迁移任务。"""
    service = _service(ctx)
    payload = ctx.read_json()
    try:
        return ApiResult(202, service.start_storage_migrate(payload.get("target")))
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


def repair_service(ctx: ApiContext):
    """取得安全修复服务；先拒绝非本机请求，再检查服务是否装配。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "安全修复只允许在本机操作")
    service = ctx.host.repair
    if service is None:
        raise _ApiError(503, "本实例未装配安全修复服务")
    return service


def repair_status(ctx: ApiContext) -> ApiResult:
    """返回安全修复诊断结果。"""
    try:
        return ApiResult(200, repair_service(ctx).status())
    except RepairError as exc:
        raise _ApiError(exc.status, str(exc)) from None


def repair_run(ctx: ApiContext) -> ApiResult:
    """执行已确认的安全修复，并保留失败时已完成的动作。"""
    service = repair_service(ctx)
    payload = ctx.read_json()
    try:
        return ApiResult(200, service.run(payload.get("confirm")))
    except RepairError as exc:
        return ApiResult(exc.status, exc.to_document())


def handle_repair(ctx: ApiContext) -> ApiResult:
    """分派 ``/api/repair/status`` 与 ``/api/repair/run``。"""
    segments = ctx.segments
    if len(segments) != 3 or segments[:2] != ("api", "repair"):
        raise _ApiError(404, "未找到该路径")
    action = segments[2]
    if action == "status":
        if ctx.method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return repair_status(ctx)
    if action == "run":
        if ctx.method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return repair_run(ctx)
    raise _ApiError(404, "未找到该路径")


def cleanup_service(ctx: ApiContext):
    """取得残留资源清理服务;仅本机可用。"""
    if not ctx.client_is_local():
        raise _ApiError(403, "清理残留资源只允许在本机操作")
    service = ctx.host.library_cleanup
    if service is None:
        raise _ApiError(503, "本实例未装配残留资源清理服务")
    return service


def cleanup_job(ctx: ApiContext, service) -> ApiResult:
    """返回残留资源清理任务快照。"""
    return ApiResult(200, service.job())


def cleanup_scan(ctx: ApiContext, service) -> ApiResult:
    """启动后台扫描残留资源(请求体为空或空对象)。"""
    ctx.read_empty_json()
    try:
        return ApiResult(202, service.start_scan())
    except LibraryCleanupError as exc:
        raise _ApiError(exc.status, str(exc)) from None


def cleanup_run(ctx: ApiContext, service) -> ApiResult:
    """确认后启动后台清理残留资源。"""
    payload = ctx.read_json()
    try:
        return ApiResult(202, service.start_cleanup(payload.get("confirm")))
    except LibraryCleanupError as exc:
        raise _ApiError(exc.status, str(exc)) from None


def handle_cleanup(ctx: ApiContext) -> ApiResult:
    """分派 ``/api/library/cleanup/{job,scan,run}``。"""
    service = cleanup_service(ctx)
    segments = ctx.segments
    if len(segments) != 4 or segments[:3] != ("api", "library", "cleanup"):
        raise _ApiError(404, "未找到该路径")
    action = segments[3]
    method = ctx.method
    if action == "job":
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return cleanup_job(ctx, service)
    if action == "scan":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return cleanup_scan(ctx, service)
    if action == "run":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return cleanup_run(ctx, service)
    raise _ApiError(404, "未找到该路径")


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/library/**`` 路径分派，并保留服务与来源检查顺序。"""
    segments = ctx.segments
    if len(segments) >= 3 and segments[:3] == ("api", "library", "cleanup"):
        return handle_cleanup(ctx)
    if ctx.host.library_location is None:
        raise _ApiError(503, "本实例未装配存储位置服务")
    if not ctx.client_is_local():
        raise _ApiError(403, "存储位置只允许在本机操作")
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
    if action == "storage-migrate" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return storage_migrate(ctx)
    if action == "adopt" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return adopt(ctx)
    if action == "open" and len(segments) == 3:
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return open_location(ctx)
    raise _ApiError(404, "未找到该路径")
