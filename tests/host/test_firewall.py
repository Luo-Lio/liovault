"""防火墙放行:状态查询、已有规则跳过与提权路径。"""

from types import SimpleNamespace

from host import firewall


def test_rule_name_includes_port():
    """规则名按端口区分,同一端口不会重复堆规则。"""
    assert firewall.rule_name(10721) == "LioVault LAN 10721"


def test_status_reports_rule_state(monkeypatch):
    """状态文档带平台、端口、规则名、是否存在与是否已提权。"""
    monkeypatch.setattr(firewall, "_is_windows", lambda: True)
    monkeypatch.setattr(firewall, "_is_admin", lambda: False)
    monkeypatch.setattr(firewall, "_rule_exists", lambda port: False)
    assert firewall.status(10721) == {
        "supported": True,
        "port": 10721,
        "ruleName": "LioVault LAN 10721",
        "ruleExists": False,
        "admin": False,
    }


def test_ensure_rule_skips_existing_rule(monkeypatch):
    """已有规则时不再调用 netsh。"""
    monkeypatch.setattr(
        firewall,
        "status",
        lambda port: {
            "supported": True,
            "port": port,
            "ruleName": firewall.rule_name(port),
            "ruleExists": True,
            "admin": False,
        },
    )
    calls = []
    monkeypatch.setattr(firewall, "_run", lambda *args, **kwargs: calls.append(args))
    result = firewall.ensure_rule(10721)
    assert result["ok"] is True
    assert calls == []


def test_ensure_rule_requests_elevation_when_not_admin(monkeypatch):
    """普通进程走 UAC 提权,规则名带空格的参数保持为一个整体。"""
    state = {"exists": False}
    calls = []

    def fake_run(args, timeout=30.0):
        calls.append(args)
        if args[0] == "powershell":
            state["exists"] = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(firewall, "_is_windows", lambda: True)
    monkeypatch.setattr(firewall, "_is_admin", lambda: False)
    monkeypatch.setattr(firewall, "_rule_exists", lambda port: state["exists"])
    monkeypatch.setattr(firewall, "_run", fake_run)

    result = firewall.ensure_rule(10721)
    assert result["ok"] is True
    assert calls[0][0] == "powershell"
    script = calls[0][-1]
    assert "'name=\"LioVault LAN 10721\"'" in script
    assert "'localport=10721'" in script


def test_ensure_rule_runs_netsh_directly_when_admin(monkeypatch):
    """已提权时直接调用 netsh,不再弹 UAC。"""
    state = {"exists": False}
    calls = []

    def fake_run(args, timeout=30.0):
        calls.append(args)
        if args[0] == "netsh":
            state["exists"] = True
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(firewall, "_is_windows", lambda: True)
    monkeypatch.setattr(firewall, "_is_admin", lambda: True)
    monkeypatch.setattr(firewall, "_rule_exists", lambda port: state["exists"])
    monkeypatch.setattr(firewall, "_run", fake_run)

    result = firewall.ensure_rule(10721)
    assert result["ok"] is True
    assert calls[0][0] == "netsh"
    assert "name=LioVault LAN 10721" in calls[0]


def test_ensure_rule_is_noop_off_windows(monkeypatch):
    """非 Windows 平台不查询也不改系统,直接说明不需要放行。"""
    monkeypatch.setattr(firewall, "_is_windows", lambda: False)
    monkeypatch.setattr(firewall, "_run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应运行命令")))
    result = firewall.ensure_rule(10721)
    assert result["supported"] is False
    assert result["ok"] is False
