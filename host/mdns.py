"""mDNS 自动发现。

局域网开启时向 ``_dsv._tcp.local.`` 广播本服务:服务名带主机名与库身份短
码,SRV 记录携带**实际端口**,TXT 带 ``path=/``。局域网关闭即注销(发
goodbye);端口或绑定变化时重建注册。二维码与手填地址是兜底,不依赖本模块。

实现走 ``zeroconf`` 库(纯 Python + ifaddr);**该库不是硬依赖**:未安装时
:class:`Advertiser` 全部操作降级为空操作,服务功能不受影响,只是无法被
自动发现。
"""

from __future__ import annotations

import contextlib
import socket
from typing import Any

from host.netinfo import local_ipv4_addresses

__all__ = ["SERVICE_TYPE", "Advertiser", "lan_addresses", "service_name"]

#: 广播的服务类型(局域网内按它浏览就能找到本服务)。
SERVICE_TYPE = "_dsv._tcp.local."


def lan_addresses(lan_address: str) -> list[str]:
    """列出要在 mDNS 上宣告的 IPv4 地址。

    选择口径与面板地址、二维码一致，见 :func:`host.netinfo.local_ipv4_addresses`：
    过滤回环与链路本地地址，默认路由所在网卡优先。

    Args:
        lan_address: 设置的绑定地址;``0.0.0.0`` = 全部网卡。

    Returns:
        list[str]: 可宣告的 IPv4 地址;指定具体地址时只有它(回环或非法值
        为空)。收集失败为空列表(宣告不了,服务照常)。

    复杂度:
        时间 O(网卡数),空间 O(网卡数)。
    """
    return local_ipv4_addresses(lan_address)


def service_name(short_id: str) -> str:
    """构造实例名:``dsv-<主机名>-<库短码>._dsv._tcp.local.``。

    Args:
        short_id: 库身份短码(``library_id`` 前 8 位;空则只有主机名)。

    Returns:
        str: 合法的 mDNS 实例名(标号内不合法字符折叠成 ``-``,超长截断)。

    复杂度:
        时间/空间 O(主机名长度)。
    """
    import re

    host = re.sub(r"[^0-9A-Za-z-]+", "-", socket.gethostname().lower()).strip("-") or "host"
    label = f"dsv-{host}-{short_id}".lower() if short_id else f"dsv-{host}"
    label = label[:63]
    return f"{label}.{SERVICE_TYPE}"


class Advertiser:
    """``_dsv._tcp`` 的 mDNS 注册器(未装 zeroconf 时全部操作为空)。

    Args:
        port: 实际监听端口(SRV 记录带它)。
        lan_enabled: 局域网开关(关 = 不广播)。
        lan_address: 绑定地址(地址选择见 :func:`lan_addresses`)。
        short_id: 库身份短码(实例名后缀,区分同网多台库)。
    """

    def __init__(self, port: int, lan_enabled: bool, lan_address: str, short_id: str = "") -> None:
        """登记参数;首个 update 时才触碰 zeroconf。"""
        self._port = int(port)
        self._lan_enabled = bool(lan_enabled)
        self._lan_address = lan_address
        self._short_id = short_id
        self._zc: Any = None
        self._info: Any = None

    def update(self, port: int, lan_enabled: bool, lan_address: str) -> None:
        """按新设置重建注册;任何失败静默(发现是尽力而为的服务)。

        Args:
            port: 新端口。
            lan_enabled: 新开关。
            lan_address: 新绑定地址。

        Returns:
            None

        复杂度:
            时间 O(注册握手),空间 O(1)。
        """
        try:
            self._unregister()
            self._port, self._lan_enabled, self._lan_address = int(port), bool(lan_enabled), lan_address
            self._register()
        except Exception:
            self._teardown()

    def stop(self) -> None:
        """注销并释放(幂等)。"""
        with contextlib.suppress(Exception):
            self._unregister()
        self._teardown()

    # --- 内部 ---------------------------------------------------------------

    def _register(self) -> None:
        """局域网开且地址非空时注册服务;zeroconf 缺失直接跳过。"""
        if not self._lan_enabled or self._port <= 0:
            return
        try:
            from zeroconf import ServiceInfo, Zeroconf
        except ImportError:
            return
        addresses = lan_addresses(self._lan_address)
        if not addresses:
            return
        self._zc = Zeroconf()
        self._info = ServiceInfo(
            SERVICE_TYPE,
            service_name(self._short_id),
            addresses=[socket.inet_aton(address) for address in addresses],
            port=self._port,
            properties={"path": "/"},
        )
        self._zc.register_service(self._info)

    def _unregister(self) -> None:
        """注销当前注册(goodbye);未注册时为空。"""
        if self._zc is not None and self._info is not None:
            self._zc.unregister_service(self._info)
        self._teardown()

    def _teardown(self) -> None:
        """关闭 zeroconf 实例(没有注册也允许存在空实例)。"""
        if self._zc is not None:
            with contextlib.suppress(Exception):
                self._zc.close()
        self._zc = None
        self._info = None
