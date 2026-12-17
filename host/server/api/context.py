"""API 领域处理器共享的请求上下文与响应类型。"""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from host.server.host import LibraryHost


@dataclass(frozen=True)
class ApiResult:
    """领域处理器返回的状态码、文档与附加响应头。"""

    status: int
    document: dict[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)


class ApiContext:
    """把 HTTP 处理器能力收窄成领域处理器需要的请求接口。

    处理器类由多个 mixin 组合而成，静态类型看不到完整方法集，因此这里用
    ``Any`` 持有它，只暴露领域模块真正需要的操作。传输层仍是
    ``_ApiRoutesMixin``。
    """

    def __init__(self, handler: Any, path: str, method: str) -> None:
        self._handler = handler
        self.path = path
        self.method = method
        self.segments = tuple(segment for segment in path.split("/") if segment)

    @property
    def host(self) -> LibraryHost:
        """当前服务的装配对象。"""
        return self._handler.host

    @property
    def raw_path(self) -> str:
        """带查询串的原始请求路径。"""
        return self._handler.path

    @property
    def query(self) -> dict[str, list[str]]:
        """解析后的查询参数。"""
        return urllib.parse.parse_qs(
            urllib.parse.urlsplit(self.raw_path).query,
            keep_blank_values=True,
        )

    def read_json(self) -> dict:
        """读取并解析 JSON 请求体。"""
        return self._handler._read_api_json()

    def read_empty_json(self) -> None:
        """读取可选的空对象请求体;空体或 ``{}`` 均接受。"""
        self._handler._read_api_json_empty()

    def drain_body(self) -> None:
        """读掉并丢弃请求体。"""
        self._handler._drain_api_body()

    def client_is_local(self) -> bool:
        """请求是否来自本机回环地址。"""
        return self._handler._client_is_local()

    def client_ip(self) -> str:
        """TCP 对端地址。"""
        return self._handler._client_ip()

    def authenticated(self) -> bool:
        """请求是否已认证（本机回环或有效凭证）。"""
        return self._handler._request_authenticated()

    def auth_token(self) -> str:
        """当前请求携带的凭证令牌。"""
        return self._handler._auth_token()

    def auth_cookie_header(self, token: str, max_age: int) -> dict[str, str]:
        """构造认证 cookie 响应头。"""
        return self._handler._auth_cookie_header(token, max_age)

    def write_origin_allowed(self) -> bool:
        """写请求是否通过跨站来源检查。"""
        return self._handler._write_origin_allowed()

    def panel_info(self) -> dict:
        """调用面板 mixin 的只读状态文档。"""
        return self._handler._panel_info()
