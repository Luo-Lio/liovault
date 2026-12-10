"""局域网 IPv4 地址选择。

面板地址、二维码、mDNS 宣告与 ``Host`` 白名单共用这里的选择口径。主机名
解析（``getaddrinfo(gethostname())``）的顺序由 DNS 决定，可能把链路本地、
虚拟网卡或 VPN 地址排在前面；这里改为先取默认路由的源地址，再按「非公网
地址优先」排序，并过滤回环、未指定、组播与 ``169.254.0.0/16``。

显式设置 ``lanAddress`` 时只返回该地址：服务只绑这一块网卡，其他地址连不上。
"""

from __future__ import annotations

import ipaddress
import socket

__all__ = ["local_ipv4_addresses"]

#: UDP connect 只做路由查找，不发送数据包；固定目标避免依赖 DNS 解析。
_ROUTE_PROBE = ("192.0.2.1", 9)


def _usable(parsed: ipaddress.IPv4Address) -> bool:
    """地址能否作为局域网访问地址。

    Args:
        parsed: 已解析的 IPv4 地址。

    Returns:
        bool: 回环、未指定、组播与链路本地地址为 ``False``。

    复杂度:
        时间/空间 O(1)。
    """
    return not (
        parsed.is_loopback
        or parsed.is_unspecified
        or parsed.is_multicast
        or parsed.is_link_local
    )


def _default_route_address() -> str | None:
    """查询默认路由使用的本机 IPv4 地址。

    UDP ``connect`` 只触发路由选择，不会发包；没有默认路由或查询失败时返回
    ``None``。

    Returns:
        str | None: 默认路由源地址；不可用时 ``None``。

    复杂度:
        时间 O(1)，空间 O(1)。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(_ROUTE_PROBE)
        address = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()
    try:
        parsed = ipaddress.IPv4Address(address)
    except ValueError:
        return None
    return str(parsed) if _usable(parsed) else None


def _is_local_address(address: str) -> bool:
    """地址是否确实绑在本机某个网卡上。

    主机名解析结果可能包含 DNS 里的过期或外部记录；尝试绑定一个临时 UDP
    端口可以无副作用地区分本机地址与只存在于 DNS 的地址。

    Args:
        address: IPv4 地址字符串。

    Returns:
        bool: 能绑定到本机地址时为 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind((address, 0))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def _hostname_addresses() -> list[str]:
    """按主机名解析本机 IPv4 地址并去重（保持解析顺序）。

    Returns:
        list[str]: 可用地址；解析失败为空列表。

    复杂度:
        时间 O(网卡数 + 解析耗时)，空间 O(网卡数)。
    """
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address in addresses:
            continue
        try:
            parsed = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if _usable(parsed) and _is_local_address(address):
            addresses.append(address)
    return addresses


def local_ipv4_addresses(lan_address: str = "0.0.0.0") -> list[str]:
    """列出可公布的局域网 IPv4 地址，默认路由所在地址排在最前。

    Args:
        lan_address: 绑定地址；``0.0.0.0`` 表示全部网卡。具体 IPv4 地址只
            返回它；回环、IPv6 或其他非法字面值返回空列表。

    Returns:
        list[str]: 非回环、非链路本地地址，去重且非公网地址优先；
            没有可用地址时为空列表。

    复杂度:
        时间 O(网卡数)，空间 O(网卡数)。
    """
    if lan_address and lan_address != "0.0.0.0":
        try:
            parsed = ipaddress.ip_address(lan_address)
        except ValueError:
            return []
        if isinstance(parsed, ipaddress.IPv4Address) and _usable(parsed):
            return [str(parsed)]
        return []
    addresses = _hostname_addresses()
    default = _default_route_address()
    if default and default not in addresses:
        addresses.append(default)

    def rank(address: str) -> tuple[int, int]:
        parsed = ipaddress.IPv4Address(address)
        return (0 if not parsed.is_global else 1, 0 if address == default else 1)

    addresses.sort(key=rank)
    return addresses
