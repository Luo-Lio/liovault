"""日志、面板状态、实例唤起、设置与会话 API。"""

from __future__ import annotations

from host.server._common import _ApiError, merge_settings_doc
from host.server.api.context import ApiContext, ApiResult


def logs(ctx: ApiContext) -> ApiResult:
    """返回日志尾部。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    raw_limit = ctx.query.get("limit", [None])[0]
    try:
        limit = int(raw_limit) if raw_limit is not None else 200
    except (TypeError, ValueError):
        limit = 200
    if not 1 <= limit <= 1000:
        limit = 200
    lines = ctx.host.log_reader(limit) if ctx.host.log_reader is not None else []
    return ApiResult(200, {"lines": lines, "file": "liovault.log"})


def panel_info(ctx: ApiContext) -> ApiResult:
    """返回控制面板状态文档。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    return ApiResult(200, ctx.panel_info())


def firewall(ctx: ApiContext) -> ApiResult:
    """读取或放行 Windows 防火墙入站规则(只对本机端口)。

    Args:
        ctx: 请求上下文。

    Returns:
        ApiResult: 200 与 :func:`host.firewall.status` / :func:`host.firewall.ensure_rule`
        的结果文档。

    Raises:
        _ApiError: 方法不允许。

    复杂度:
        时间 O(netsh 启动 + 可能的用户确认),空间 O(1)。
    """
    from host import firewall as firewall_rules

    port = int(getattr(ctx.host, "port", 0) or 0)
    if ctx.method in ("GET", "HEAD"):
        return ApiResult(200, firewall_rules.status(port))
    if ctx.method == "POST":
        ctx.drain_body()
        return ApiResult(200, firewall_rules.ensure_rule(port))
    raise _ApiError(405, "只接受 GET/POST", {"Allow": "GET, POST"})


def activate_instance(ctx: ApiContext) -> ApiResult:
    """唤起已运行的单实例窗口。"""
    if ctx.method != "POST":
        raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
    ctx.drain_body()
    if ctx.host.activate_fn is None:
        raise _ApiError(503, "本实例未装配单实例唤起回调")
    ctx.host.activate_fn()
    return ApiResult(200, {"ok": True})


def settings(ctx: ApiContext) -> ApiResult:
    """读取设置，或按部分更新语义写入设置。"""
    if ctx.method in ("GET", "HEAD"):
        if ctx.host.settings_reader is None:
            raise _ApiError(503, "本实例未装配设置")
        return ApiResult(200, ctx.host.settings_reader().to_dict())
    if ctx.method == "POST":
        if ctx.host.settings_applier is None:
            raise _ApiError(503, "本实例未装配设置")
        payload = ctx.read_json()
        try:
            merged = merge_settings_doc(ctx.host.settings_reader(), payload)
        except ValueError as exc:
            raise _ApiError(400, str(exc)) from None
        auth = ctx.host.auth
        if (
            payload.get("lanEnabled") is True
            and auth is not None
            and not auth.password_set
            and auth.device_count == 0
        ):
            raise _ApiError(400, "请先设置访问密码或配对设备，再开启局域网访问")
        return ApiResult(200, ctx.host.settings_applier(merged).to_dict())
    raise _ApiError(405, "只接受 GET/POST", {"Allow": "GET, POST"})


def session(ctx: ApiContext) -> ApiResult:
    """返回当前会话身份与启动时间。"""
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    auth = ctx.host.auth
    return ApiResult(
        200,
        {
            "local": ctx.client_is_local(),
            "lan": ctx.host.lan_enabled,
            "authenticated": ctx.authenticated(),
            "passwordSet": bool(auth and auth.password_set),
            "startedAt": ctx.host.started_at,
        },
    )
