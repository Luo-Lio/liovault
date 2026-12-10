"""认证、配对与设备管理 API。"""

from __future__ import annotations

from typing import Any

from host.auth import DEVICE_TTL, AuthStore
from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult


def _require_auth(ctx: ApiContext) -> AuthStore:
    """取得认证存储；未装配时按原行为返回 503。"""
    auth = ctx.host.auth
    if auth is None:
        raise _ApiError(503, "本实例未装配访问控制")
    return auth


def status(ctx: ApiContext) -> ApiResult:
    """返回本机/局域网与登录状态。"""
    auth = ctx.host.auth
    authenticated = ctx.authenticated()
    document: dict[str, Any] = {
        "local": ctx.client_is_local(),
        "lan": ctx.host.lan_enabled,
        "authenticated": authenticated,
        "passwordSet": bool(auth and auth.password_set),
    }
    if authenticated and auth is not None:
        document["deviceCount"] = auth.device_count
    return ApiResult(200, document)


def login(ctx: ApiContext) -> ApiResult:
    """用访问密码换取会话 cookie。"""
    auth = _require_auth(ctx)
    client = ctx.client_ip()
    payload = ctx.read_json()
    retry = auth.check_rate("login", client)
    if retry is not None:
        raise _ApiError(429, "尝试次数过多，请稍后再试", {"Retry-After": str(retry)})
    if not auth.password_set:
        raise _ApiError(409, "尚未设置访问密码，请先在主页设置的「连接」里设置")
    candidate = payload.get("password")
    if not isinstance(candidate, str) or not candidate:
        raise _ApiError(400, "密码不能为空")
    if not auth.check_password(candidate):
        auth.record_rate_failure("login", client)
        raise _ApiError(401, "密码不正确")
    auth.record_rate_success("login", client)
    token, ttl = auth.create_session()
    return ApiResult(
        200,
        {"ok": True, "kind": "session", "expiresIn": ttl},
        ctx.auth_cookie_header(token, ttl),
    )


def logout(ctx: ApiContext) -> ApiResult:
    """注销当前会话并清除 cookie。"""
    auth = _require_auth(ctx)
    ctx.drain_body()
    auth.forget_session(ctx.auth_token())
    return ApiResult(200, {"ok": True}, ctx.auth_cookie_header("", 0))


def redeem_pairing(ctx: ApiContext) -> ApiResult:
    """兑换配对码并签发设备令牌。"""
    auth = _require_auth(ctx)
    client = ctx.client_ip()
    payload = ctx.read_json()
    retry = auth.check_rate("redeem", client)
    if retry is not None:
        raise _ApiError(429, "尝试次数过多，请稍后再试", {"Retry-After": str(retry)})
    result = auth.redeem_pairing(payload.get("code"), payload.get("name"))
    if result is None:
        auth.record_rate_failure("redeem", client)
        raise _ApiError(401, "配对码无效或已过期")
    auth.record_rate_success("redeem", client)
    device, token = result
    return ApiResult(
        200,
        {"ok": True, "device": device, "token": token},
        ctx.auth_cookie_header(token, DEVICE_TTL),
    )


def password(ctx: ApiContext) -> ApiResult:
    """设置或修改访问密码。"""
    auth = _require_auth(ctx)
    payload = ctx.read_json()
    auth.set_password(payload.get("password"), keep_token=ctx.auth_token())
    return ApiResult(200, {"ok": True})


def pairing(ctx: ApiContext) -> ApiResult:
    """读取待兑换配对码，或创建新的配对码。"""
    auth = _require_auth(ctx)
    if ctx.method in ("GET", "HEAD"):
        return ApiResult(200, {"pairing": auth.pending_pairing()})
    payload = ctx.read_json()
    return ApiResult(200, auth.create_pairing(payload.get("label")))


def devices(ctx: ApiContext) -> ApiResult:
    """列出已配对设备。"""
    auth = _require_auth(ctx)
    return ApiResult(200, {"devices": auth.list_devices()})


def revoke_device(ctx: ApiContext, device_id: str) -> ApiResult:
    """撤销指定设备令牌。"""
    auth = _require_auth(ctx)
    ctx.drain_body()
    if not auth.revoke_device(device_id):
        raise _ApiError(404, "未找到该设备")
    return ApiResult(200, {"ok": True})


def handle(ctx: ApiContext) -> ApiResult:
    """按 ``/api/auth/**`` 路径分派，并保留原有的方法限制与检查顺序。"""
    path = ctx.path
    method = ctx.method
    if path == "/api/auth/status":
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return status(ctx)
    if ctx.host.auth is None:
        raise _ApiError(503, "本实例未装配访问控制")
    if path == "/api/auth/login":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return login(ctx)
    if path == "/api/auth/logout":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return logout(ctx)
    if path == "/api/auth/pairing/redeem":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return redeem_pairing(ctx)
    if path == "/api/auth/password":
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        return password(ctx)
    if path == "/api/auth/pairing":
        if method not in ("GET", "HEAD", "POST"):
            raise _ApiError(405, "只接受 GET/POST", {"Allow": "GET, POST"})
        return pairing(ctx)
    if path == "/api/auth/devices":
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        return devices(ctx)
    if path.startswith("/api/auth/devices/") and path.endswith("/revoke"):
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        device_id = path[len("/api/auth/devices/"):-len("/revoke")].strip("/")
        return revoke_device(ctx, device_id)
    raise _ApiError(404, "未找到该路径")
