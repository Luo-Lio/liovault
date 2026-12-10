"""控制面板、二维码与诊断导出。"""

from __future__ import annotations

import time
import urllib.parse
from datetime import datetime, timezone
from xml.sax.saxutils import escape as _svg_escape

from core.library.manifest import read_manifest
from core.version import APP_VERSION
from host.routes import DATA_CSP
from host.server._common import NO_STORE_HEADERS, _ApiError, _connection_local_ip


class _PanelRoutesMixin:
    """面板状态、二维码与本机诊断导出。"""

    def _panel_info(self) -> dict:
        """构造面板状态、访问地址、客户端数与库工具版本摘要。

        Returns:
            dict: ``/api/panel/info`` 的 JSON 文档。

        复杂度:
            时间 O(网卡地址数),空间 O(网卡地址数)。
        """
        from host.tray import lan_urls

        urls = lan_urls(self.host.lan_enabled, self.host.port, self.host.lan_address)
        current = _connection_local_ip(self.connection)
        if current:
            current_url = f"http://{current}:{self.host.port}/"
            urls = [current_url] + [url for url in urls if url != current_url]
        base = urls[0] if urls else f"http://127.0.0.1:{self.host.port}/"
        version = str(self.host.version or "0.0.1")
        try:
            manifest = read_manifest(self.host.library_root)
            if manifest is not None and manifest.tool_version:
                version = str(manifest.tool_version)
        except (OSError, TypeError, ValueError):
            version = "0.0.1"
        return {
            "schema": 1,
            "local": self._client_is_local(),
            "authenticated": self._request_authenticated(),
            "passwordSet": bool(self.host.auth and self.host.auth.password_set),
            "port": self.host.port,
            "lanEnabled": self.host.lan_enabled,
            "lanAddress": self.host.lan_address,
            "urls": urls,
            "panelUrl": base.rstrip("/") + "/panel",
            "lanClients": self.host.lan_client_count(),
            "startedAt": self.host.started_at,
            "uptimeSeconds": max(0, int(time.monotonic() - self.host._started_monotonic)),
            "version": version,
            "appVersion": APP_VERSION,
        }

    def _panel_qr(self, method: str) -> None:
        """为面板公布的精确地址生成 SVG 二维码，不接受任意目标地址。

        Args:
            method: HTTP 方法，只接受 GET 与 HEAD。

        Returns:
            None. 直接写入 SVG 或错误响应。

        Raises:
            _ApiError: 方法、target 参数不合法。

        复杂度:
            时间/空间 O(二维码矩阵面积)。
        """
        if method not in ("GET", "HEAD"):
            raise _ApiError(405, "只接受 GET/HEAD", {"Allow": "GET, HEAD"})
        query = urllib.parse.parse_qs(
            urllib.parse.urlsplit(self.path).query,
            keep_blank_values=True,
        )
        targets = query.get("target", [])
        if len(targets) != 1:
            raise _ApiError(400, "target 必须是已公布的服务地址")
        target = targets[0]
        info = self._panel_info()
        if target not in info["urls"] and target != info["panelUrl"]:
            raise _ApiError(400, "target 必须是已公布的服务地址")
        try:
            import qrcode
        except ImportError:
            self._send(
                503,
                "text/plain; charset=utf-8",
                "二维码依赖 qrcode 未安装\n".encode(),
                csp=DATA_CSP,
                extra_headers=dict(NO_STORE_HEADERS),
                head_only=method == "HEAD",
            )
            return
        code = qrcode.QRCode(border=2)
        code.add_data(target)
        code.make(fit=True)
        matrix = code.get_matrix()
        size = len(matrix)
        path = "".join(
            f"M{x} {y}h1v1h-1z"
            for y, row in enumerate(matrix)
            for x, dark in enumerate(row)
            if dark
        )
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
            f'width="{size * 8}" height="{size * 8}" role="img">'
            f"<title>{_svg_escape(target)}</title>"
            f'<rect width="{size}" height="{size}" fill="white"/>'
            f'<path d="{path}" fill="#101820"/></svg>'
        ).encode()
        self._send(
            200,
            "image/svg+xml; charset=utf-8",
            svg,
            csp=DATA_CSP,
            extra_headers=dict(NO_STORE_HEADERS),
            head_only=method == "HEAD",
        )

    def _diagnostics_export(self, method: str) -> None:
        """执行本机同源诊断导出并以附件 zip 响应。

        Args:
            method: HTTP 方法，只接受 POST。

        Returns:
            None. 直接写入 zip 或错误响应。

        Raises:
            _ApiError: 方法错误、来源跨站或本实例未装配回调。

        复杂度:
            时间/空间 O(诊断 zip 大小)。
        """
        if method != "POST":
            raise _ApiError(405, "只接受 POST", {"Allow": "POST"})
        if not self._write_origin_allowed():
            raise _ApiError(403, "跨站写请求被拒绝")
        self._drain_api_body()
        if self.host.diagnostics_fn is None:
            raise _ApiError(503, "本实例未装配诊断导出回调")
        body = self.host.diagnostics_fn()
        if not isinstance(body, bytes):
            raise TypeError("diagnostics_fn 必须返回 bytes")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        self._send(
            200,
            "application/zip",
            body,
            csp=DATA_CSP,
            extra_headers={
                "Content-Disposition": f'attachment; filename="liovault-diagnostics-{stamp}.zip"',
                "Cache-Control": "no-store",
            },
        )
