"""采集任务 API。"""

from __future__ import annotations

from collector.tasks import DuplicateTaskError, TaskBlocked
from collector.wizard import validate_payload
from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult


def collection(ctx: ApiContext) -> ApiResult:
    """列出任务，或提交一条新的采集任务。"""
    if ctx.method == "POST":
        from core.registry import load_game_modules

        payload = ctx.read_json()
        modules = load_game_modules(ctx.host.games_root, plugins=ctx.host.plugins)
        try:
            normalized = validate_payload(
                payload,
                ctx.host.allowed_games,
                module_resolver=modules.get,
            )
        except ValueError as exc:
            raise _ApiError(400, str(exc)) from None
        try:
            task_id = ctx.host.tasks.start(normalized)
        except TaskBlocked as exc:
            raise _ApiError(409, str(exc)) from None
        except DuplicateTaskError as exc:
            raise _ApiError(409, f"{exc};已有任务 {exc.existing_id[:8]}") from None
        return ApiResult(202, {"id": task_id})

    live = [record.to_wire() for record in ctx.host.tasks.list()]
    live_ids = {doc["id"] for doc in live}
    history = [doc for doc in ctx.host.task_history if doc.get("id") not in live_ids]
    return ApiResult(200, {"tasks": history + live})


def detail(ctx: ApiContext, task_id: str) -> ApiResult:
    """读取单条任务；历史任务回落到落盘记录。"""
    try:
        return ApiResult(200, ctx.host.tasks.get(task_id).to_wire())
    except KeyError:
        for document in ctx.host.task_history:
            if document.get("id") == task_id:
                return ApiResult(200, document)
        raise _ApiError(404, "未知任务") from None


def log(ctx: ApiContext, task_id: str) -> ApiResult:
    """读取任务内存时间线；历史任务返回空列表。"""
    if ctx.host.tasks is None:
        raise _ApiError(404, "未知任务")
    try:
        ctx.host.tasks.get(task_id)
    except KeyError:
        if any(doc.get("id") == task_id for doc in ctx.host.task_history):
            return ApiResult(200, {"id": task_id, "lines": []})
        raise _ApiError(404, "未知任务") from None
    task_log = getattr(ctx.host.tasks, "task_log", None)
    lines = task_log(task_id) if callable(task_log) else []
    return ApiResult(200, {"id": task_id, "lines": lines})


def cancel(ctx: ApiContext, task_id: str) -> ApiResult:
    """请求取消任务。"""
    ctx.drain_body()
    try:
        cancelled = ctx.host.tasks.cancel(task_id)
    except KeyError:
        raise _ApiError(404, "未知任务") from None
    return ApiResult(200, {"cancelled": cancelled})


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/tasks/**`` 路径分派，并保留原有的方法限制与检查顺序。"""
    segments = ctx.segments
    method = ctx.method
    param = segments[2] if len(segments) > 2 else None
    if len(segments) == 4 and segments[3] == "log":
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return log(ctx, segments[2])
    if param is None:
        if method in ("GET", "HEAD", "POST"):
            return collection(ctx)
        raise _ApiError(405, "只接受 GET/POST", {"Allow": "GET, POST"})
    if len(segments) == 4 and segments[3] == "cancel":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return cancel(ctx, param)
    if len(segments) == 3:
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return detail(ctx, param)
    raise _ApiError(404, "未找到该路径")
