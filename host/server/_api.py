"""``/api`` 传输层：认证门、JSON 响应与面板/诊断特例。"""

from __future__ import annotations

from host.auth import AuthError
from host.server._common import OPEN_API_PATHS, _ApiError
from host.server.api.context import ApiContext
from host.server.api.dispatch import dispatch


class _ApiRoutesMixin:
    """``/api/**`` 的传输骨架；领域逻辑在 :mod:`host.server.api`。"""

    def _api(self, path: str, method: str) -> None:
        """执行一条 ``/api`` 请求：认证 → 领域分派 → JSON 响应。

        Args:
            path: 解码后的请求路径(``/api/...``)。
            method: ``GET`` / ``HEAD`` / ``POST``。

        Returns:
            None

        复杂度:
            时间由动作决定(起任务 O(1),列任务 O(任务数))。
        """
        try:
            if not self._request_authenticated() and path not in OPEN_API_PATHS:
                # 保留路由分派前的认证检查;非本机权限门已在 _serve 中执行。
                raise _ApiError(401, "需要访问凭证", {"WWW-Authenticate": "Bearer"})
            if path == "/api/panel/qr.svg":
                self._panel_qr(method)
                return
            if path == "/api/diagnostics":
                self._diagnostics_export(method)
                return
            result = dispatch(ApiContext(self, path, method))
        except AuthError as exc:
            self._fail(exc.status, exc.message)
            return
        except _ApiError as exc:
            self._fail(exc.status, exc.message, extra_headers=exc.headers)
            return
        self._send_json(
            result.status,
            result.document,
            method=method,
            extra_headers=result.headers,
        )
