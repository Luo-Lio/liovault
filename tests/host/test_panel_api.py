"""控制面板静态路由、进程 API、二维码与诊断导出的用例。"""

import json
import sys
import urllib.parse

import pytest

from core.version import APP_VERSION
from host.server import VIEWER_CSP, LibraryHost
from host.server import _panel as panel_module
from tests.helpers import get, post, raw


@pytest.fixture
def panel_host(tmp_path):
    """用临时 viewer 根启动面板 API 服务，按 pages/panel 布局提供页面。"""
    library = tmp_path / "library"
    library.mkdir()
    (library / "manifest.json").write_text(
        json.dumps({
            "schema": 1,
            "tool_version": "9.8.7",
            "generated_at": "2026-11-10T00:00:00Z",
            "games": [],
        }),
        encoding="utf-8",
    )
    viewer = tmp_path / "viewer"
    panel_page = viewer / "app" / "pages" / "panel" / "index.html"
    panel_page.parent.mkdir(parents=True)
    panel_page.write_text("<main>panel fixture</main>", encoding="utf-8")
    (viewer / "index.html").write_text("<main>home</main>", encoding="utf-8")
    host = LibraryHost(
        library,
        viewer,
        games_root=tmp_path / "games",
        lan_enabled=True,
        lan_address="0.0.0.0",
        version="0.0.1",
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


def test_panel_routes_map_both_paths_to_panel_html(panel_host):
    """/panel 与 /panel/ 都映射到 pages/panel/index.html，并沿用观看层 CSP。"""
    for path in ("/panel", "/panel/"):
        response = get(panel_host, path)
        assert response.status == 200
        assert response.body == b"<main>panel fixture</main>"
        assert response.headers["Content-Security-Policy"] == VIEWER_CSP


def test_panel_info_contains_runtime_fields_and_manifest_version(panel_host, monkeypatch):
    """面板信息提供契约字段，地址由托盘 helper 生成，版本读 manifest。"""
    from host import tray

    monkeypatch.setattr(
        tray,
        "lan_urls",
        lambda enabled, port, address: [f"http://192.168.1.8:{port}/", f"http://10.0.0.3:{port}/"],
    )
    response = get(panel_host, "/api/panel/info")
    assert response.status == 200
    info = json.loads(response.body)
    assert set(info) == {
        "schema", "local", "authenticated", "passwordSet", "port", "lanEnabled",
        "lanAddress", "urls", "panelUrl", "lanClients", "startedAt",
        "uptimeSeconds", "version", "appVersion",
    }
    assert info["schema"] == 1
    assert info["local"] is True
    assert info["port"] == panel_host.port
    assert info["lanEnabled"] is True
    assert info["lanAddress"] == "0.0.0.0"
    assert info["urls"] == [
        f"http://192.168.1.8:{panel_host.port}/",
        f"http://10.0.0.3:{panel_host.port}/",
    ]
    assert info["panelUrl"] == f"http://192.168.1.8:{panel_host.port}/panel"
    assert info["lanClients"] == 0
    assert info["startedAt"].endswith("Z")
    assert isinstance(info["uptimeSeconds"], int) and info["uptimeSeconds"] >= 0
    assert info["version"] == "9.8.7"
    assert info["appVersion"] == APP_VERSION


def test_panel_firewall_reports_status_and_runs_fix(panel_host, monkeypatch):
    """防火墙接口:GET 返回状态,POST 触发一次放行并返回结果。"""
    from host import firewall

    monkeypatch.setattr(
        firewall,
        "status",
        lambda port: {
            "supported": True,
            "port": port,
            "ruleName": f"LioVault LAN {port}",
            "ruleExists": False,
            "admin": False,
        },
    )
    info = json.loads(get(panel_host, "/api/panel/firewall").body)
    assert info["port"] == panel_host.port
    assert info["ruleExists"] is False

    calls = []
    monkeypatch.setattr(
        firewall,
        "ensure_rule",
        lambda port: calls.append(port) or {"ok": True, "message": "已放行", "port": port, "ruleExists": True},
    )
    response = post(panel_host, "/api/panel/firewall", {})
    assert response.status == 200
    assert json.loads(response.body)["ok"] is True
    assert calls == [panel_host.port]


def test_panel_info_counts_unique_recent_lan_clients_and_expires_old_entries(panel_host):
    """局域网客户端按 IP 去重，超过 120 秒后不再计入面板响应。"""
    panel_host.note_client("192.168.1.10")
    panel_host.note_client("192.168.1.10")
    panel_host.note_client("10.0.0.5")
    info = json.loads(get(panel_host, "/api/panel/info").body)
    assert info["lanClients"] == 2

    with panel_host._client_lock:
        panel_host._client_seen["192.168.1.10"] -= 121
        panel_host._client_seen["10.0.0.5"] -= 121
    info = json.loads(get(panel_host, "/api/panel/info").body)
    assert info["lanClients"] == 0


def test_panel_info_forwards_bound_address_to_url_builder(panel_host, monkeypatch):
    """面板把当前绑定地址交给地址构造，而不是固定展开全部网卡。"""
    from host import tray

    seen = []

    def fake(enabled, port, address):
        seen.append((enabled, port, address))
        return [f"http://10.9.8.7:{port}/"]

    monkeypatch.setattr(tray, "lan_urls", fake)
    panel_host.lan_address = "10.9.8.7"
    info = json.loads(get(panel_host, "/api/panel/info").body)
    assert seen == [(True, panel_host.port, "10.9.8.7")]
    assert info["urls"] == [f"http://10.9.8.7:{panel_host.port}/"]
    assert info["panelUrl"] == f"http://10.9.8.7:{panel_host.port}/panel"
    assert info["lanAddress"] == "10.9.8.7"


def test_panel_info_puts_connection_interface_first(panel_host, monkeypatch):
    """从特殊网卡打开面板时，该网卡地址排最前，即使枚举列表里没有。"""
    from host import tray

    monkeypatch.setattr(
        tray,
        "lan_urls",
        lambda enabled, port, address: [
            f"http://192.168.31.33:{port}/",
            f"http://10.0.0.3:{port}/",
        ],
    )
    monkeypatch.setattr(panel_module, "_connection_local_ip", lambda connection: "192.168.188.3")
    info = json.loads(get(panel_host, "/api/panel/info").body)
    assert info["urls"] == [
        f"http://192.168.188.3:{panel_host.port}/",
        f"http://192.168.31.33:{panel_host.port}/",
        f"http://10.0.0.3:{panel_host.port}/",
    ]
    assert info["panelUrl"] == f"http://192.168.188.3:{panel_host.port}/panel"


def test_connection_local_ip_ignores_loopback_and_invalid():
    """回环、IPv6 与异常套接字都不产生二维码目标。"""
    from types import SimpleNamespace

    assert panel_module._connection_local_ip(
        SimpleNamespace(getsockname=lambda: ("192.168.188.3", 5555))
    ) == "192.168.188.3"
    assert panel_module._connection_local_ip(
        SimpleNamespace(getsockname=lambda: ("127.0.0.1", 5555))
    ) is None
    assert panel_module._connection_local_ip(
        SimpleNamespace(getsockname=lambda: ("::1", 5555, 0, 0))
    ) is None

    def boom():
        raise OSError("closed")

    assert panel_module._connection_local_ip(SimpleNamespace(getsockname=boom)) is None


def test_panel_qr_rejects_unlisted_target_and_reports_missing_dependency(panel_host, monkeypatch):
    """二维码目标必须属于已公开地址；qrcode 不存在时返回 503 纯文本。"""
    bad = get(panel_host, "/api/panel/qr.svg?target=http%3A%2F%2Fevil.example%2F")
    assert bad.status == 400

    from host import tray

    target_url = f"http://127.0.0.1:{panel_host.port}/"
    monkeypatch.setattr(tray, "lan_urls", lambda enabled, port, address: [target_url])
    monkeypatch.setitem(sys.modules, "qrcode", None)
    target = urllib.parse.quote(target_url, safe="")
    missing = get(panel_host, f"/api/panel/qr.svg?target={target}")
    assert missing.status == 503
    assert missing.headers["Content-Type"].startswith("text/plain")


def test_panel_qr_returns_svg_with_escaped_title(panel_host, monkeypatch):
    """可用 qrcode 时返回 SVG，标题按 XML 规则转义目标地址。"""
    pytest.importorskip("qrcode")
    from host import tray

    target_value = f"http://127.0.0.1:{panel_host.port}/?x=1&y=2"
    monkeypatch.setattr(tray, "lan_urls", lambda enabled, port, address: [target_value])
    encoded = urllib.parse.quote(target_value, safe="")
    response = get(panel_host, f"/api/panel/qr.svg?target={encoded}")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("image/svg+xml")
    assert b"<title>http://127.0.0.1:" in response.body
    assert b"&amp;y=2</title>" in response.body


def test_panel_qr_accepts_current_connection_interface(panel_host, monkeypatch):
    """二维码接口接受面板当前连接网卡地址，即使它不在枚举列表里。"""
    pytest.importorskip("qrcode")
    from host import tray

    monkeypatch.setattr(
        tray,
        "lan_urls",
        lambda enabled, port, address: [f"http://192.168.31.33:{port}/"],
    )
    monkeypatch.setattr(panel_module, "_connection_local_ip", lambda connection: "192.168.188.3")
    target = f"http://192.168.188.3:{panel_host.port}/"
    encoded = urllib.parse.quote(target, safe="")
    response = get(panel_host, f"/api/panel/qr.svg?target={encoded}")
    assert response.status == 200
    assert response.headers["Content-Type"].startswith("image/svg+xml")


def test_diagnostics_export_returns_zip_and_requires_local_same_origin(panel_host, monkeypatch):
    """诊断包返回附件 zip，跨站或非本机请求被拒。"""
    panel_host.diagnostics_fn = lambda: b"zip-data"
    response = post(panel_host, "/api/diagnostics", {})
    assert response.status == 200
    assert response.body == b"zip-data"
    assert response.headers["Content-Type"] == "application/zip"
    assert response.headers["Content-Disposition"].startswith("attachment; filename=\"liovault-diagnostics-")
    assert response.headers["Cache-Control"] == "no-store"

    cross_site = raw(
        panel_host,
        "POST",
        "/api/diagnostics",
        body=b"{}",
        headers={"Origin": "http://evil.example"},
    )
    assert cross_site.status == 403

    from host.server import _RequestHandler

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)
    remote = raw(panel_host, "POST", "/api/diagnostics", body=b"{}")
    assert remote.status == 403


def test_diagnostics_export_without_callback_returns_503(panel_host):
    """未装配诊断回调时明确返回 503。"""
    assert post(panel_host, "/api/diagnostics", {}).status == 503


def test_instance_activate_calls_callback_and_enforces_guards(panel_host, monkeypatch):
    """单实例唤起回调只在本机同源 POST 上调用，未装配时返回 503。"""
    calls = []
    panel_host.activate_fn = lambda: calls.append("activate")
    response = post(panel_host, "/api/instance/activate", {})
    assert response.status == 200
    assert json.loads(response.body) == {"ok": True}
    assert calls == ["activate"]

    cross_site = raw(
        panel_host,
        "POST",
        "/api/instance/activate",
        body=b"{}",
        headers={"Origin": "http://evil.example"},
    )
    assert cross_site.status == 403
    assert calls == ["activate"]

    from host.server import _RequestHandler

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)
    remote = raw(panel_host, "POST", "/api/instance/activate", body=b"{}")
    assert remote.status == 403
    assert calls == ["activate"]

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: True)
    panel_host.activate_fn = None
    assert post(panel_host, "/api/instance/activate", {}).status == 503
