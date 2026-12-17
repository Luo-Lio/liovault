"""HTTP 传输、认证判定与请求分发骨架。"""

from __future__ import annotations

import contextlib
import json
import urllib.parse
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING

from host.auth import COOKIE_PREFIX
from host.routes import (
    DATA_CSP,
    LOGIN_PATHS,
    VIEWER_CSP,
    _csp_for,
    game_page_target,
    is_page_path,
)
from host.server._common import (
    API_MAX_BODY,
    LOGIN_ASSETS,
    LOOPBACK_HOSTS,
    NO_STORE_HEADERS,
    OPEN_API_PATHS,
    READ_METHODS,
    REMOTE_API_PATHS,
    SOCKET_TIMEOUT,
    _ApiError,
    _compress_if_accepted,
    _json_bytes,
    _local_interface_hosts,
)

if TYPE_CHECKING:
    from host.server.host import LibraryHost


class _RequestHandlerBase(BaseHTTPRequestHandler):
    """只读观看服务的请求处理骨架;认证、路由与 API 由 mixin 提供。

    所有安全判定都在 :meth:`_serve` 里逐条 fail-closed:Host → 路由 → 方法白名单 → 内容。
    """

    host: LibraryHost

    # 不回显 Python 版本,也不把请求写进日志(令牌/路径不入日志;测试输出保持干净)。
    server_version = "dsv-host"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    # 停摆连接 60s 后由套接字超时回收,不占线程。
    timeout = SOCKET_TIMEOUT

    def log_message(self, format: str, *args) -> None:
        """吞掉访问日志。

        Args:
            format: 日志格式串(未使用)。
            *args: 日志参数(未使用)。

        Returns:
            None
        """
        return None

    def do_GET(self) -> None:
        """GET 入口。"""
        self._respond("GET")

    def do_HEAD(self) -> None:
        """HEAD 入口(与 GET 同头,不带正文)。"""
        self._respond("HEAD")

    def _respond(self, method: str) -> None:
        """统一入口:客户端断开按正常结束处理,其它未预期异常转成 500。

        浏览器刷新、关闭标签或拖动视频时会主动断开连接,写响应遇到的
        ``ConnectionError`` 不是服务内部错误;此时不再尝试写 500,也不把
        异常交给 ``socketserver`` 打印请求线程栈。

        Args:
            method: 请求方法。

        复杂度:
            时间 O(响应大小),空间同阶。
        """
        try:
            self._serve(method)
        except ConnectionError:
            self.close_connection = True
        except Exception as exc:
            try:
                self._fail(500, f"内部错误: {type(exc).__name__}: {exc}")
            except ConnectionError:
                self.close_connection = True

    def handle_one_request(self) -> None:
        """读请求行时对端断开,按正常关闭处理。

        ``BaseHTTPRequestHandler`` 的读循环不在 :meth:`_respond` 内,客户端
        在请求行阶段重置连接时会把 ``ConnectionResetError`` 抛给
        ``socketserver``;这里统一收口。

        Returns:
            None

        复杂度:
            时间 O(请求行长度),空间 O(1)。
        """
        try:
            super().handle_one_request()
        except ConnectionError:
            self.close_connection = True

    def finish(self) -> None:
        """收尾 flush 遇到对端断开时静默结束。

        Returns:
            None

        复杂度:
            时间 O(1),空间 O(1)。
        """
        with contextlib.suppress(ConnectionError):
            super().finish()

    def _serve(self, method: str) -> None:
        """Host 校验 → 路由解析 → 方法白名单 → 发送内容。

        Args:
            method: 请求方法。

        复杂度:
            时间 O(响应大小),空间同阶。
        """
        if not self._host_allowed():
            self._fail(403, "Host 头不是本机回环地址")
            return
        client_ip = self.client_address[0] if self.client_address else ""
        self.host.note_client(client_ip)
        decoded = self._decoded_path()
        if decoded is None:
            self._fail(400, "请求路径无效")
            return
        if decoded == "/api" or decoded.startswith("/api/"):
            # 存储位置只能在运行服务的那台机器上操作;先于认证判定,
            # 局域网请求无论有没有凭证都得到 403(不是 401)。
            local_only_path = (
                decoded.startswith(("/api/library/", "/api/repair/"))
                or decoded == "/api/repair"
            )
            if local_only_path and not self._client_is_local():
                message = (
                    "安全修复只允许在本机操作"
                    if decoded == "/api/repair" or decoded.startswith("/api/repair/")
                    else "存储位置只允许在本机操作"
                )
                self._fail(403, message)
                return
            if not self._request_authenticated() and decoded not in OPEN_API_PATHS:
                # 先判凭证再判路由:无凭证的非本机请求统一得到 401。
                self._fail(401, "需要访问凭证", extra_headers={"WWW-Authenticate": "Bearer"})
                return
            if not self._client_is_local() and not self._remote_api_allowed(decoded, method):
                self._fail(403, "远程访问只允许查看资源")
                return
            # API 只在这个实例确实装配了某项能力时存在,否则 404(fail-closed)。
            standalone_api = decoded in {
                "/api/logs/tail",
                "/api/panel/info",
                "/api/panel/firewall",
                "/api/panel/qr.svg",
                "/api/diagnostics",
                "/api/instance/activate",
                "/api/session",
                "/api/settings",
                "/api/import/scan",
                "/api/import/pick",
                "/api/plugins",
                "/api/repair/status",
                "/api/repair/run",
                "/api/library/cleanup/job",
                "/api/library/cleanup/scan",
                "/api/library/cleanup/run",
                "/api/translations/fetch",
            } or decoded.startswith(("/api/auth/", "/api/update/", "/api/plugins/"))
            if (
                self.host.tasks is None
                and self.host.uninstall_fn is None
                and self.host.library_location is None
                and not standalone_api
            ):
                self._fail(404, "未找到该路径")
                return
            if method not in ("GET", "HEAD", "POST"):
                self._fail(405, "任务 API 只接受 GET/HEAD/POST", extra_headers={"Allow": "GET, HEAD, POST"})
                return
            self._api(decoded, method)
            return
        if not self._request_authenticated():
            if decoded in LOGIN_PATHS or decoded in LOGIN_ASSETS:
                pass
            elif is_page_path(decoded, self.host.allowed_games) and method in ("GET", "HEAD"):
                query = urllib.parse.urlsplit(self.path).query
                target = decoded + (("?" + query) if query else "")
                self._redirect(302, "/login?next=" + urllib.parse.quote(target, safe=""))
                return
            else:
                self._fail(401, "需要访问凭证")
                return
        if decoded in ("/panel", "/panel/") and not self._client_is_local():
            self._fail(403, "远程访问只允许查看资源")
            return
        page_target = game_page_target(decoded, self.host.allowed_games)
        if page_target is not None and method in READ_METHODS:
            query = urllib.parse.urlsplit(self.path).query
            self._redirect(302, page_target + (("?" + query) if query else ""))
            return
        route = self._route()
        if route is None:
            # 未登记路径一律 404(含目录请求:不返回目录列表)。
            self._fail(404, "未找到该路径")
            return
        if method not in READ_METHODS:
            # 已登记路径上的写方法:405 + Allow(方法白名单)。
            self._fail(405, "只读服务只接受 GET/HEAD", extra_headers={"Allow": "GET, HEAD"})
            return
        if route.file is not None:
            # 静态/库内文件:支持 Range(206/416),缓存头按路由覆盖。
            self._send_file(route, method)
            return
        content_type, body, headers = self._content(route)
        body, extra = _compress_if_accepted(body, content_type, self.headers.get("Accept-Encoding"))
        if extra:
            headers = {**headers, **extra}
        self._send(
            200,
            content_type,
            body,
            csp=_csp_for(route.kind),
            extra_headers=headers,
            head_only=method == "HEAD",
        )

    @staticmethod
    def _remote_api_allowed(path: str, method: str) -> bool:
        """判断非本机请求是否命中只读观看 API 白名单。"""
        if (path, method) in REMOTE_API_PATHS:
            return True
        parts = path.split("/")
        return (
            method in READ_METHODS
            and len(parts) == 5
            and parts[1] == "api"
            and parts[2] == "games"
            and bool(parts[3])
            and parts[4] == "view"
        )

    def _send_json(
        self,
        status: int,
        doc: dict,
        *,
        method: str = "GET",
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        """发送 JSON 响应(与 ``/api`` 相同的压缩与缓存头)。

        Args:
            status: HTTP 状态码。
            doc: 可 JSON 序列化的文档。
            method: 请求方法;``HEAD`` 只发头。
            extra_headers: 附加响应头(如 ``Set-Cookie``)。

        Returns:
            None

        复杂度:
            时间 O(响应大小),空间同阶。
        """
        body, extra = _compress_if_accepted(
            _json_bytes(doc), "application/json; charset=utf-8", self.headers.get("Accept-Encoding")
        )
        headers = dict(NO_STORE_HEADERS)
        headers.update(extra)
        if extra_headers:
            headers.update(extra_headers)
        self._send(
            status,
            "application/json; charset=utf-8",
            body,
            csp=DATA_CSP,
            extra_headers=headers,
            head_only=method == "HEAD",
        )

    def _redirect(self, status: int, location: str) -> None:
        """发送一个带 ``Location`` 的空响应(未认证页面跳登录用)。

        Args:
            status: 3xx 状态码。
            location: 目标地址。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self._send(
            status,
            "text/html; charset=utf-8",
            b"",
            csp=VIEWER_CSP,
            extra_headers={"Location": location, "Cache-Control": "no-store", "Connection": "close"},
        )

    def _client_ip(self) -> str:
        """返回 TCP 对端地址(限速键;取不到时为空串)。"""
        return self.client_address[0] if self.client_address else ""

    def _auth_cookie_name(self) -> str:
        """按监听端口生成 cookie 名,避免同机多实例互相覆盖。"""
        host = (self.headers.get("Host") or "").strip()
        port = ""
        if host.startswith("["):
            end = host.find("]")
            rest = host[end + 1:] if end > 0 else ""
            if rest.startswith(":"):
                port = rest[1:]
        elif ":" in host:
            port = host.rsplit(":", 1)[1]
        return f"{COOKIE_PREFIX}_{port}" if port.isdigit() else COOKIE_PREFIX

    def _auth_token(self) -> str:
        """从 cookie 或 ``Authorization: Bearer`` 取凭证令牌。"""
        name = self._auth_cookie_name()
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == name and value:
                try:
                    return urllib.parse.unquote(value)
                except ValueError:
                    return ""
        authorization = (self.headers.get("Authorization") or "").strip()
        if authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return ""

    def _valid_credential(self) -> bool:
        """当前请求是否带有效凭证(会话或设备令牌)。"""
        token = self._auth_token()
        return bool(token and self.host.auth is not None and self.host.auth.authenticate(token))

    def _request_authenticated(self) -> bool:
        """本机回环或带有效凭证的请求视为已认证。"""
        return self._client_is_local() or self._valid_credential()

    def _auth_cookie_header(self, token: str, max_age: int) -> dict[str, str]:
        """构造认证 cookie 响应头。

        Args:
            token: 令牌;``max_age<=0`` 时为空串(清除 cookie)。
            max_age: 有效期秒数。

        Returns:
            dict: ``Set-Cookie`` 与 ``Cache-Control``。
        """
        name = self._auth_cookie_name()
        if max_age <= 0:
            value = f"{name}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
        else:
            value = (
                f"{name}={urllib.parse.quote(token, safe='')}; Path=/; "
                f"Max-Age={int(max_age)}; HttpOnly; SameSite=Lax"
            )
        return {"Set-Cookie": value, "Cache-Control": "no-store"}

    def _client_is_local(self) -> bool:
        """判定请求是否来自本机(回环地址;读写分界线)。

        Returns:
            bool: 客户端地址是回环为 ``True``。

        复杂度:
            时间/空间 O(1)。
        """
        client = self.client_address[0] if self.client_address else ""
        return client in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _write_origin_allowed(self) -> bool:
        """写请求的跨站信号检查:外来 ``Origin`` 或跨站 ``Sec-Fetch-Site`` 拒绝。

        浏览器跨站 POST 必带其一;``curl`` 之类本地工具两者都不带,放行。
        来源认证由 :meth:`_request_authenticated` 单独判定:跨站信号通过不等于
        有权限,未认证的局域网请求仍会在 :meth:`_api` 被 401。

        Returns:
            bool: 允许为 ``True``。

        复杂度:
            时间/空间 O(头长度)。
        """
        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin != self._own_origin():
            return False
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        return fetch_site != "cross-site"

    def _own_origin(self) -> str:
        """按 ``Host`` 头拼出本服务的 http 来源。

        Returns:
            str: ``http://<Host>``(Host 校验已保证是回环名)。

        复杂度:
            时间/空间 O(头长度)。
        """
        return "http://" + (self.headers.get("Host") or "").strip()

    def _read_api_json(self) -> dict:
        """读取并解析 API 请求体(上限 :data:`API_MAX_BODY`,必须是 JSON 对象)。

        Returns:
            dict: 解析后的请求体。

        Raises:
            _ApiError: 413(超限)、400(不是合法 JSON 对象)。

        复杂度:
            时间/空间 O(请求体大小)。
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > API_MAX_BODY:
            raise _ApiError(413, "请求体过大")
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise _ApiError(400, "请求体不是合法 JSON") from None
        if not isinstance(doc, dict):
            raise _ApiError(400, "请求体必须是 JSON 对象")
        return doc

    def _read_api_json_empty(self) -> None:
        """读取可选请求体:空体、空白或空 JSON 对象均接受,其余报 400。

        Raises:
            _ApiError: 413(超限)、400(不是合法 JSON 对象或含字段)。

        复杂度:
            时间/空间 O(请求体大小)。
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > API_MAX_BODY:
            raise _ApiError(413, "请求体过大")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw.strip():
            return
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise _ApiError(400, "请求体不是合法 JSON") from None
        if not isinstance(doc, dict):
            raise _ApiError(400, "请求体必须是 JSON 对象")
        if doc:
            raise _ApiError(400, "该接口不接受参数")

    def _drain_api_body(self) -> None:
        """读掉无 payload 端点(取消)的请求体,避免 keep-alive 连接错位。

        Raises:
            _ApiError: 413(超限)。

        复杂度:
            时间 O(请求体大小),空间 O(1)。
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > API_MAX_BODY:
            raise _ApiError(413, "请求体过大")
        if length > 0:
            self.rfile.read(length)

    def _host_allowed(self) -> bool:
        """校验 ``Host`` 头是否指向本机(防 DNS rebinding)。

        端口不参与判定:攻击页面的来源是 ``evil.example:<端口>``,主机名本身即已暴露。
        局域网关闭:只接受回环名;局域网开启:另接受
        **本机网卡的地址**(请求能到达本服务本身就已通过绑定层,这里是防
        DNS rebinding 把恶意域名解析到本机)。

        Returns:
            bool: 合法为 ``True``;缺失或外来主机名一律 ``False``。

        复杂度:
            时间 O(头长度 + 网卡数)(LAN 开启时;网卡快照缓存一次)。
        """
        value = (self.headers.get("Host") or "").strip()
        if not value:
            return False
        if value.startswith("["):  # IPv6 字面量形如 [::1]:8080
            end = value.find("]")
            host = value[1:end] if end > 0 else ""
        else:
            host = value.rsplit(":", 1)[0] if ":" in value else value
        host = host.lower()
        if host in LOOPBACK_HOSTS:
            return True
        if not self.host.lan_enabled:
            return False
        # 客户端从哪块网卡进来，Host 就是那块网卡的地址；即使主机名解析
        # 没枚举到这块特殊网卡，也应当放行（地址由本连接本身证明是本机的）。
        try:
            local = str(self.connection.getsockname()[0]).lower()
        except (IndexError, OSError, TypeError):
            local = ""
        if local and host == local:
            return True
        return host in _local_interface_hosts()

    def _serve_lan_only(self) -> bool:
        """局域网是否开启(暴露给 ``/api/session`` 的口径)。"""
        return self.host.lan_enabled

    def _decoded_path(self) -> str | None:
        """解析请求路径(**先解码再判定**);非法编码/控制字符/反斜杠 → ``None``。

        先解码是必需的:``%2e%2e`` 必须与 ``..`` 一样被拒绝,不能只查原始串。

        Returns:
            str | None: 解码后的路径(不含查询串)。

        复杂度:
            时间 O(路径长度),空间同阶。
        """
        raw = urllib.parse.urlsplit(self.path).path
        try:
            decoded = urllib.parse.unquote(raw, errors="strict")
        except UnicodeDecodeError:
            return None
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded):
            return None
        if "\\" in decoded:
            return None
        return decoded

    def _fail(
        self, status: int, message: str, extra_headers: Mapping[str, str] | None = None
    ) -> None:
        """发送最小错误响应(不回显请求路径),并关闭连接。

        错误路径**不读请求体**而直接关连接:只读服务本来就会拒绝所有带体的方法,
        读掉请求体只会给本地攻击面增加阻塞点。

        Args:
            status: HTTP 状态码(403/404/405/500)。
            message: 简短原因(纯文本)。
            extra_headers: 额外响应头(如 405 的 ``Allow``)。

        Returns:
            None

        复杂度:
            时间 O(1),空间 O(1)。
        """
        headers = {"Connection": "close"}
        if extra_headers:
            headers.update(extra_headers)
        body = f"{status} {message}\n".encode()
        # 错误响应同样带 nosniff 与 CSP(所有响应一致);正文是纯文本,取观看层 CSP。
        self._send(status, "text/plain; charset=utf-8", body, csp=VIEWER_CSP, extra_headers=headers)

    def _send_not_modified(self, extra_headers: Mapping[str, str] | None = None) -> None:
        """发送 ``304 Not Modified``:只回验证器与缓存策略,不回正文。

        Args:
            extra_headers: 与 200 一致的缓存头(``Cache-Control`` 等)。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self.send_response(304)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _send(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        csp: str,
        extra_headers: Mapping[str, str] | None = None,
        head_only: bool = False,
    ) -> None:
        """发送一个完整响应。

        所有响应都带 ``X-Content-Type-Options: nosniff`` 与**按路径**的 CSP;
        ``HEAD`` 只发头部(``Content-Length`` 仍为实体长度)。

        Args:
            status: HTTP 状态码。
            content_type: ``Content-Type``。
            body: 正文字节。
            csp: 该路径的 ``Content-Security-Policy``。
            extra_headers: 附加响应头。
            head_only: 为 ``True`` 时不写正文(HEAD)。

        Returns:
            None

        复杂度:
            时间 O(正文大小),空间 O(1)。
        """
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", csp)
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _reject_write(self) -> None:
        """非 ``GET/HEAD`` 方法的入口(见类尾的方法别名)。

        Returns:
            None

        复杂度:
            时间 O(响应大小),空间同阶。
        """
        self._respond(self.command)

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _reject_write
