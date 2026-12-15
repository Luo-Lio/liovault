"""翻译源取回 API：观看层经本机服务读取译文，避开浏览器跨域限制。"""

from __future__ import annotations

from host.server._common import _ApiError
from host.server.api.context import ApiContext, ApiResult
from host.translation_source import TranslationSourceError


def fetch(ctx: ApiContext) -> ApiResult:
    """``GET /api/translations/fetch?url=<源地址>[&refresh=1][&variant=hans]``。

    Args:
        ctx: 请求上下文。

    Returns:
        ApiResult: 200 与译文映射；错误见下。

    Raises:
        _ApiError: 方法不允许、未装配服务、缺少地址或上游失败。

    复杂度:
        时间/空间 O(译文大小)。
    """
    if ctx.method not in ("GET", "HEAD"):
        raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
    service = getattr(ctx.host, "translation_source", None)
    if service is None:
        raise _ApiError(503, "本实例未装配翻译源")
    url = ctx.query.get("url", [None])[0]
    if not isinstance(url, str) or not url.strip():
        raise _ApiError(400, "url 必须是非空字符串")
    refresh = ctx.query.get("refresh", ["0"])[0] in ("1", "true")
    variant = ctx.query.get("variant", ["hant"])[0]
    try:
        document = service.fetch(url.strip(), refresh=refresh, variant=variant)
    except ValueError as exc:
        raise _ApiError(400, str(exc)) from None
    except TranslationSourceError as exc:
        raise _ApiError(502, str(exc)) from None
    if ctx.method == "HEAD":
        return ApiResult(200, {})
    return ApiResult(200, document, {"Cache-Control": "no-store"})
