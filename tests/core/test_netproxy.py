"""核心网络代理：地址归一化、代理处理器与动态 opener。"""

from __future__ import annotations

import urllib.request

import pytest

import core.netproxy as netproxy_module
from core.netproxy import ProxyOpener, build_opener, normalize_proxy


def test_normalize_proxy_accepts_host_port_and_scheme():
    """省略协议时补 http；带协议与末尾斜杠都归一化。"""
    assert normalize_proxy("") == ""
    assert normalize_proxy("   ") == ""
    assert normalize_proxy("127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert normalize_proxy("http://127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert normalize_proxy("https://proxy.example:8443/") == "https://proxy.example:8443"


@pytest.mark.parametrize(
    "bad",
    [
        "socks5://127.0.0.1:7891",
        "http://",
        "http://host:notaport",
        "http://host:80/path",
    ],
)
def test_normalize_proxy_rejects_unsupported(bad):
    """不支持 SOCKS、缺主机、坏端口与带路径的地址。"""
    with pytest.raises(ValueError):
        normalize_proxy(bad)


def test_build_opener_installs_proxy_handler():
    """代理串同时用于 http 与 https。"""
    opener = build_opener("127.0.0.1:7890")
    handlers = [
        handler for handler in opener.handlers
        if isinstance(handler, urllib.request.ProxyHandler)
    ]
    assert len(handlers) == 1
    assert handlers[0].proxies == {
        "http": "http://127.0.0.1:7890",
        "https": "http://127.0.0.1:7890",
    }


def test_build_opener_without_proxy_is_direct():
    """空代理串不注册代理处理器，不会吸附系统代理。"""
    opener = build_opener("")
    assert not [
        handler for handler in opener.handlers
        if isinstance(handler, urllib.request.ProxyHandler)
    ]


def test_loopback_requests_bypass_proxy(monkeypatch):
    """本机回环地址不经过代理，其余主机照常走代理。"""
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    opener = build_opener("127.0.0.1:7890")
    handler = next(
        item for item in opener.handlers
        if isinstance(item, urllib.request.ProxyHandler)
    )

    local = urllib.request.Request("http://127.0.0.1:10721/api/session")
    assert handler.proxy_open(local, "http://127.0.0.1:7890", "http") is None
    assert local.has_proxy() is False

    remote = urllib.request.Request("http://example.test/x")
    handler.proxy_open(remote, "http://127.0.0.1:7890", "http")
    assert remote.has_proxy() is True


def test_proxy_opener_follows_provider_and_caches(monkeypatch):
    """同一代理只构建一次；提供者变化后重建。"""
    current = {"value": ""}
    built = []
    real_build = netproxy_module.build_opener

    def fake_build(proxy=""):
        built.append(proxy)
        return real_build(proxy)

    monkeypatch.setattr(netproxy_module, "build_opener", fake_build)
    opener = ProxyOpener(lambda: current["value"])
    first = opener._opener()
    assert opener._opener() is first
    current["value"] = "127.0.0.1:7890"
    second = opener._opener()
    assert second is not first
    assert built == ["", "http://127.0.0.1:7890"]


def test_proxy_opener_falls_back_to_direct_on_bad_provider():
    """提供者异常或给出非法地址时退回直连，不向调用方抛异常。"""

    def broken():
        raise RuntimeError("provider failed")

    assert ProxyOpener(broken)._opener() is not None
    assert ProxyOpener(lambda: "socks5://127.0.0.1:7891")._opener() is not None
