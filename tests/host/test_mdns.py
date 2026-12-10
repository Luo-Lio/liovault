"""mDNS 自动发现用例:命名、地址选择与进程内真发现。"""

import pytest

from host.mdns import SERVICE_TYPE, Advertiser, lan_addresses, service_name


def test_service_type_is_dsv_tcp():
    """服务类型固定为 ``_dsv._tcp.local.``。"""
    assert SERVICE_TYPE == "_dsv._tcp.local."


def test_service_name_uses_host_and_short_id(monkeypatch):
    """实例名 = dsv-主机名-库短码;主机名里的非法字符折叠成 ``-``。"""
    import socket

    monkeypatch.setattr(socket, "gethostname", lambda: "My PC_测试机")
    name = service_name("a3b46ae5")
    assert name.endswith("._dsv._tcp.local.")
    label = name[: -len(SERVICE_TYPE)].rstrip(".")
    assert label == "dsv-my-pc-a3b46ae5"
    assert len(label) <= 63
    assert service_name("")[: -len(SERVICE_TYPE)].rstrip(".") == "dsv-my-pc"


def test_lan_addresses_specific_address_wins():
    """指定具体地址只宣告它;回环、IPv6 与非法值宣告无意义 → 空。"""
    assert lan_addresses("192.168.1.5") == ["192.168.1.5"]
    assert lan_addresses("127.0.0.1") == []
    assert lan_addresses("::1") == []
    assert lan_addresses("not-an-address") == []


def test_lan_addresses_wildcard_delegates_to_shared_selector(monkeypatch):
    """0.0.0.0 交给共享选择器，过滤与排序口径和面板一致。"""
    import host.mdns as mdns_module

    calls = []

    def fake(address):
        calls.append(address)
        return ["192.168.1.5"]

    monkeypatch.setattr(mdns_module, "local_ipv4_addresses", fake)
    assert lan_addresses("0.0.0.0") == ["192.168.1.5"]
    assert calls == ["0.0.0.0"]


def test_advertiser_without_zeroconf_is_noop(monkeypatch):
    """未装 zeroconf:全部操作静默空操作(发现降级,服务不受影响)。"""

    class _Hidden:
        def find_module(self, name, path=None):
            return self if name == "zeroconf" else None

        def load_module(self, name):
            raise ImportError("hidden")

    monkeypatch.setitem(__import__("sys").modules, "zeroconf", None)  # None = 视为未安装
    advertiser = Advertiser(8765, lan_enabled=True, lan_address="0.0.0.0", short_id="x")
    advertiser.update(8765, True, "0.0.0.0")  # 不应抛
    advertiser.stop()


@pytest.mark.network
def test_advertiser_registers_and_stops_real_discovery():
    """进程内真发现:注册后能按类型解析出端口与地址;stop 后解析不到。"""
    zeroconf = pytest.importorskip("zeroconf")
    import socket
    import time

    addresses = lan_addresses("0.0.0.0")
    if not addresses:
        pytest.skip("本机没有非回环 IPv4 地址")
    port = 47653  # 不真监听也行:mDNS 只宣告元数据
    advertiser = Advertiser(port, lan_enabled=True, lan_address="0.0.0.0", short_id="test01")
    advertiser.update(port, True, "0.0.0.0")
    try:
        zc = zeroconf.Zeroconf()
        try:
            deadline = time.time() + 10
            info = None
            while time.time() < deadline and info is None:
                info = zc.get_service_info(SERVICE_TYPE, service_name("test01"), timeout=1000)
            assert info is not None, "10s 内未能发现服务(可能组播被环境挡住)"
            assert info.port == port
            resolved = {socket.inet_ntoa(bytes(item)) for item in info.addresses}
            assert resolved & set(addresses)
            assert info.properties.get(b"path") == b"/"
        finally:
            zc.close()
    finally:
        advertiser.stop()
    # goodbye 之后解析不到(留一点时间让注销包飞)。
    zc = zeroconf.Zeroconf()
    try:
        time.sleep(1)
        assert zc.get_service_info(SERVICE_TYPE, service_name("test01"), timeout=1500) is None
    finally:
        zc.close()


@pytest.mark.network
def test_advertiser_disabled_does_not_register():
    """局域网关:不注册(发现侧看不到)。"""
    zeroconf = pytest.importorskip("zeroconf")

    advertiser = Advertiser(47654, lan_enabled=False, lan_address="0.0.0.0")
    advertiser.update(47654, False, "0.0.0.0")
    try:
        zc = zeroconf.Zeroconf()
        try:
            assert zc.get_service_info(SERVICE_TYPE, service_name("test02"), timeout=1200) is None
        finally:
            zc.close()
    finally:
        advertiser.stop()
