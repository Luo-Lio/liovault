"""请求处理器:把传输骨架与 API、面板、静态路由组合起来。"""

from __future__ import annotations

from host.server._api import _ApiRoutesMixin
from host.server._handler_base import _RequestHandlerBase
from host.server._panel import _PanelRoutesMixin
from host.server._static import _StaticRoutesMixin


class _RequestHandler(
    _ApiRoutesMixin,
    _PanelRoutesMixin,
    _StaticRoutesMixin,
    _RequestHandlerBase,
):
    """只读观看服务的请求处理器。"""
