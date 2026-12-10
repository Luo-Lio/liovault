"""局域网地址选择：过滤、排序与显式绑定地址。"""

import socket

from host import netinfo


def _infos(*addresses):
    """构造 ``getaddrinfo`` 形态的 IPv4 结果。"""
    return [(socket.AF_INET, None, None, "", (address, 0)) for address in addresses]


def test_wildcard_filters_link_local_and_puts_default_route_first(monkeypatch):
    """默认路由所在网卡排最前；链路本地、回环与重复项被过滤。"""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: _infos(
            "169.254.55.217",
            "2.0.0.1",
            "192.168.224.1",
            "192.168.31.33",
            "192.168.31.33",
            "127.0.0.1",
        ),
    )
    monkeypatch.setattr(netinfo, "_default_route_address", lambda: "192.168.31.33")
    monkeypatch.setattr(netinfo, "_is_local_address", lambda address: True)
    assert netinfo.local_ipv4_addresses("0.0.0.0") == [
        "192.168.31.33",
        "192.168.224.1",
        "2.0.0.1",
    ]


def test_wildcard_keeps_private_before_public_without_default_route(monkeypatch):
    """没有默认路由时仍按非公网地址优先排序。"""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: _infos("2.0.0.1", "10.0.0.8", "192.168.1.5"),
    )
    monkeypatch.setattr(netinfo, "_default_route_address", lambda: None)
    monkeypatch.setattr(netinfo, "_is_local_address", lambda address: True)
    assert netinfo.local_ipv4_addresses("0.0.0.0") == [
        "10.0.0.8",
        "192.168.1.5",
        "2.0.0.1",
    ]


def test_wildcard_drops_addresses_not_assigned_to_a_local_nic(monkeypatch):
    """主机名解析出的外部地址只要没绑在本机网卡上就被过滤。"""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: _infos("203.0.113.9", "192.168.1.5"),
    )
    monkeypatch.setattr(netinfo, "_default_route_address", lambda: None)
    monkeypatch.setattr(netinfo, "_is_local_address", lambda address: address == "192.168.1.5")
    assert netinfo.local_ipv4_addresses("0.0.0.0") == ["192.168.1.5"]


def test_wildcard_uses_default_route_when_hostname_resolution_fails(monkeypatch):
    """主机名解析失败时仍返回默认路由地址，而不是空列表。"""

    def boom(*args, **kwargs):
        raise OSError("no resolver")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(netinfo, "_default_route_address", lambda: "192.168.1.9")
    assert netinfo.local_ipv4_addresses("0.0.0.0") == ["192.168.1.9"]


def test_specific_bind_address_is_the_only_result(monkeypatch):
    """显式绑定地址只公布它；回环、IPv6 与非法值不展开全部网卡。"""

    def unexpected(*args, **kwargs):
        raise AssertionError("显式地址不应再查主机名")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    assert netinfo.local_ipv4_addresses("192.168.188.3") == ["192.168.188.3"]
    assert netinfo.local_ipv4_addresses("127.0.0.1") == []
    assert netinfo.local_ipv4_addresses("::1") == []
    assert netinfo.local_ipv4_addresses("not-an-address") == []


def test_is_local_address_distinguishes_assigned_and_documentation_ranges():
    """本机绑定探测能区分回环地址与只存在于解析结果的地址。"""
    assert netinfo._is_local_address("127.0.0.1") is True
    assert netinfo._is_local_address("203.0.113.9") is False


def test_wildcard_without_any_address_returns_empty(monkeypatch):
    """解析失败且没有默认路由时返回空列表，由调用方决定回退地址。"""

    def boom(*args, **kwargs):
        raise OSError("no resolver")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(netinfo, "_default_route_address", lambda: None)
    assert netinfo.local_ipv4_addresses("0.0.0.0") == []
