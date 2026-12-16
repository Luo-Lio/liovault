"""外部网络请求的代理选择。

程序更新与插件更新都走这里：默认自动读系统代理（环境变量与 Windows 的
Internet 选项），也可以在设置里手填一个 HTTP(S) 代理，或强制直连。

本机回环地址永远直连：单实例唤起、内置浏览器接口这些请求不能绕进代理。
SOCKS 代理需要额外依赖，这里不支持；用户应填写 VPN 客户端提供的 HTTP 代理
端口（常见为混合端口）。
"""
from __future__ import annotations

import threading
import urllib.parse
import urllib.request
from collections.abc import Callable

#: 不经过代理的主机名（本机访问）。
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def normalize_proxy(value: str) -> str:
    """校验并归一化代理地址，空串原样返回。

    接受 ``127.0.0.1:7890``、``http://127.0.0.1:7890`` 与带账号密码的写法；
    缺省协议补成 ``http``。只支持 ``http``/``https``，不接受路径、查询或片段。

    Args:
        value: 用户填写或系统提供的代理地址。

    Returns:
        str: ``scheme://host:port`` 形式；输入为空时返回空串。

    Raises:
        ValueError: 协议不支持、缺主机、端口非法或带路径等多余部分。

    复杂度:
        时间/空间 O(地址长度)。
    """
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return ""
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("代理只支持 http/https 地址（SOCKS 代理请填客户端的 HTTP 端口）")
    if not parts.hostname:
        raise ValueError("代理地址缺少主机")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError(f"代理端口不合法：{exc}") from None
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("代理地址不能带路径、查询或片段")
    return f"{scheme}://{parts.netloc}"


def system_proxy() -> str:
    """读取系统代理（环境变量与 Windows 设置），没有或不可用时返回空串。

    PAC 自动配置脚本无法在不执行脚本的情况下解析，这类环境需要手动填写。

    Returns:
        str: 归一化后的代理地址；没有代理时为空串。

    复杂度:
        时间 O(读取系统设置)，空间 O(地址长度)。
    """
    try:
        proxies = urllib.request.getproxies()
    except Exception:
        return ""
    for scheme in ("https", "http"):
        raw = proxies.get(scheme)
        if not raw:
            continue
        try:
            return normalize_proxy(str(raw))
        except ValueError:
            continue
    return ""


class _LocalBypassProxyHandler(urllib.request.ProxyHandler):
    """代理处理器：本机回环地址直接连，其余按代理转发。"""

    def proxy_open(self, req, proxy, type):
        """对回环主机返回 None（表示不处理），其余交给父类。"""
        host = req.host or ""
        if host.startswith("["):  # IPv6 形如 [::1]:10721
            host = host[1:host.find("]")] if "]" in host else host
        else:
            host = host.split(":")[0]
        host = host.lower()
        if host in _LOOPBACK_HOSTS or host.endswith(".localhost"):
            return None
        return super().proxy_open(req, proxy, type)


def build_opener(proxy: str = "") -> urllib.request.OpenerDirector:
    """按代理地址构建 opener；空串为直连。

    Args:
        proxy: 代理地址，可带或不带协议。

    Returns:
        urllib.request.OpenerDirector: 可直接调用 ``open`` 的 opener。

    Raises:
        ValueError: 代理地址不合法。

    复杂度:
        时间/空间 O(1)（构建少量处理器）。
    """
    proxy = normalize_proxy(proxy)
    if not proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(
        _LocalBypassProxyHandler({"http": proxy, "https": proxy})
    )


class ProxyOpener:
    """按当前代理设置打开请求；代理串变化时重建 opener。

    接口只要求 ``open(request, timeout=...)``，可替换
    :func:`no_proxy_opener` 的返回值注入到各更新服务里。
    """

    def __init__(self, provider: Callable[[], str]) -> None:
        """登记代理提供者。

        Args:
            provider: 每次请求前调用，返回生效的代理地址（空串 = 直连）。

        Returns:
            None
        """
        self._provider = provider
        self._lock = threading.Lock()
        self._cached_key: str | None = None
        self._cached_opener: urllib.request.OpenerDirector | None = None

    def _opener(self) -> urllib.request.OpenerDirector:
        """取当前代理对应的 opener；同一代理只构建一次。"""
        try:
            key = normalize_proxy(self._provider() or "")
        except Exception:
            key = ""
        with self._lock:
            if self._cached_opener is None or self._cached_key != key:
                self._cached_opener = build_opener(key)
                self._cached_key = key
            return self._cached_opener

    def open(self, request, data=None, timeout=None):
        """打开请求，签名与 ``OpenerDirector.open`` 一致。"""
        opener = self._opener()
        if timeout is None:
            return opener.open(request, data=data)
        return opener.open(request, data=data, timeout=timeout)
