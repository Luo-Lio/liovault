"""跨端访问凭证用例:密码、配对码、设备令牌、401 门与设置守卫。"""

import json

import pytest

from collector.tasks import TaskManager
from host.auth import AuthError, AuthStore
from host.server import LibraryHost, _RequestHandler
from host.settings import Settings
from tests.helpers import get, post, raw


def _stub_runner(payload: dict, on_progress, should_cancel) -> str:
    """立即返回假代际 id 的 runner(不写盘、不联网)。"""
    return "g0042"


class _Clock:
    """可推进的测试时钟(epoch 秒)。"""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        """把当前时间往前推。"""
        self.now += seconds


@pytest.fixture
def auth_host(tmp_path, repo_root, tmp_library_with_g0001):
    """带访问控制与任务队列的服务(绑定回环,测试里按需伪装成局域网来源)。"""
    viewer_root = tmp_path / "viewer"
    login_root = viewer_root / "app" / "pages" / "login"
    login_root.mkdir(parents=True)
    (login_root / "index.html").write_text("<main>login fixture</main>", encoding="utf-8")
    (login_root / "style.css").write_text("body { color: red; }", encoding="utf-8")
    (login_root / "page.js").write_text("document.body.dataset.ready = 'yes';", encoding="utf-8")
    app_root = viewer_root / "app"
    (app_root / "home.js").write_text("document.body.dataset.home = 'yes';", encoding="utf-8")
    (viewer_root / "index.html").write_text("<main>home fixture</main>", encoding="utf-8")
    panel_root = app_root / "pages" / "panel"
    panel_root.mkdir(parents=True)
    (panel_root / "index.html").write_text("<main>panel fixture</main>", encoding="utf-8")
    auth = AuthStore(tmp_path / "auth.json")
    host = LibraryHost(
        tmp_library_with_g0001,
        viewer_root,
        games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner),
        allowed_games={"tskx"},
        log_reader=lambda limit: [],
        auth=auth,
        apps_reader=lambda: {"apps": []},
    )
    host.start()
    try:
        yield host, auth
    finally:
        host.stop()


def _lan(monkeypatch) -> None:
    """把所有请求伪装成非回环来源。"""
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)


def _cookie_name(host) -> str:
    """按监听端口拼认证 cookie 名。"""
    return f"liovault_auth_{host.port}"


def _headers(host, token: str | None = None) -> dict:
    """构造带认证 cookie 的请求头。"""
    headers = {}
    if token:
        headers["Cookie"] = f"{_cookie_name(host)}={token}"
    return headers


def _post_json(host, path: str, body: dict, *, token: str | None = None):
    """发 JSON POST(可带认证 cookie)。"""
    headers = _headers(host, token)
    headers["Content-Type"] = "application/json"
    return raw(host, "POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)


def _get_auth(host, path: str, token: str | None = None):
    """发带认证 cookie 的 GET。"""
    return raw(host, "GET", path, headers=_headers(host, token))


def _token_from(response) -> str:
    """从 Set-Cookie 里取认证值。"""
    cookie = response.headers.get("Set-Cookie", "")
    first = cookie.split(";", 1)[0]
    _, _, value = first.partition("=")
    return value


# --- 凭证存储单元测试 ---------------------------------------------------------


def test_password_is_hashed_and_survives_reload(tmp_path):
    """密码只以 scrypt 记录落盘;重新加载后仍能校验。"""
    path = tmp_path / "auth.json"
    store = AuthStore(path)
    store.set_password("secret123")
    raw_text = path.read_text(encoding="utf-8")
    assert "secret123" not in raw_text
    assert store.check_password("secret123")
    assert not store.check_password("wrong-pass")

    reloaded = AuthStore(path)
    assert reloaded.password_set
    assert reloaded.check_password("secret123")


def test_corrupt_auth_file_fails_loudly(tmp_path):
    """损坏的凭证文件必须报错,不能静默清空已配对设备。"""
    path = tmp_path / "auth.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AuthError):
        AuthStore(path)


def test_session_and_pairing_expire_with_clock(tmp_path):
    """会话 12 小时、配对码 10 分钟,过期后都失效。"""
    clock = _Clock()
    store = AuthStore(tmp_path / "auth.json", clock=clock)
    token, _ = store.create_session()
    assert store.authenticate(token)
    clock.advance(12 * 60 * 60 + 1)
    assert not store.authenticate(token)

    created = store.create_pairing()
    assert store.pending_pairing() is not None
    clock.advance(10 * 60 + 1)
    assert store.pending_pairing() is None
    assert store.redeem_pairing(created["code"], "phone") is None


def test_device_token_is_hashed_and_revocable(tmp_path):
    """设备令牌只存摘要;撤销后立即失效。"""
    path = tmp_path / "auth.json"
    store = AuthStore(path)
    created = store.create_pairing()
    result = store.redeem_pairing(created["code"].replace("-", "").lower(), "手机")
    assert result is not None
    device, token = result
    assert token.startswith("lvd_")
    assert store.authenticate(token)
    assert token not in path.read_text(encoding="utf-8")
    assert store.list_devices()[0]["name"] == "手机"

    assert store.revoke_device(device["id"])
    assert not store.authenticate(token)
    assert store.list_devices() == []


def test_pairing_code_is_single_use(tmp_path):
    """配对码兑换成功后马上作废。"""
    store = AuthStore(tmp_path / "auth.json")
    created = store.create_pairing()
    assert store.redeem_pairing(created["code"], "a") is not None
    assert store.redeem_pairing(created["code"], "b") is None


# --- 服务端访问门 -------------------------------------------------------------


def test_lan_without_credentials_is_401(auth_host, monkeypatch):
    """无凭证的局域网来源:接口 401,页面跳登录,库数据 401。"""
    host, _ = auth_host
    _lan(monkeypatch)

    assert get(host, "/api/tasks").status == 401
    assert _post_json(host, "/api/tasks", {"game": "tskx"}).status == 401
    assert get(host, "/api/apps").status == 401

    page = get(host, "/")
    assert page.status == 302
    assert page.headers["Location"].startswith("/login?next=")

    for path in ("/tskx", "/app/games/tskx/index.html"):
        response = get(host, path)
        assert response.status == 302, path
        assert response.headers["Location"].startswith("/login?next="), path

    for path in ("/login", "/login.html"):
        page = get(host, path)
        assert page.status == 200
        assert page.body == b"<main>login fixture</main>"

    css = get(host, "/app/pages/login/style.css")
    script = get(host, "/app/pages/login/page.js")
    assert css.status == script.status == 200
    assert css.body == b"body { color: red; }"
    assert script.body == b"document.body.dataset.ready = 'yes';"
    assert get(host, "/app/home.js").status == 401
    assert get(host, "/app/pages/login/index.html").status == 401

    session = json.loads(get(host, "/api/session").body)
    assert session["local"] is False
    assert session["authenticated"] is False


def test_loopback_never_needs_credentials(auth_host):
    """本机回环不需要登录即可读任务和控制面板。"""
    host, _ = auth_host
    assert get(host, "/api/tasks").status == 200
    assert get(host, "/panel").status == 200
    session = json.loads(get(host, "/api/session").body)
    assert session["local"] is True
    assert session["authenticated"] is True


def test_password_login_allows_viewing_and_logout(auth_host, monkeypatch):
    """密码登录后可读取观看资源,退出后会话失效。"""
    host, auth = auth_host
    auth.set_password("secret123")
    _lan(monkeypatch)

    assert _post_json(host, "/api/auth/login", {"password": "wrong-pass"}).status == 401
    response = _post_json(host, "/api/auth/login", {"password": "secret123"})
    assert response.status == 200
    token = _token_from(response)
    assert token

    for path in ("/", "/lib/manifest.json", "/stats.json", "/app/home.js"):
        assert _get_auth(host, path, token).status == 200, path
    for path in ("/panel", "/panel/"):
        assert _get_auth(host, path, token).status == 403, path

    logout = _post_json(host, "/api/auth/logout", {}, token=token)
    assert logout.status == 200
    assert "Max-Age=0" in logout.headers["Set-Cookie"]
    assert _get_auth(host, "/api/games", token).status == 401


def test_password_login_rate_limit(auth_host, monkeypatch):
    """连续 10 次失败后锁定,正确密码也要等。"""
    host, auth = auth_host
    auth.set_password("secret123")
    _lan(monkeypatch)

    for _ in range(10):
        assert _post_json(host, "/api/auth/login", {"password": "wrong-pass"}).status == 401
    limited = _post_json(host, "/api/auth/login", {"password": "secret123"})
    assert limited.status == 429
    assert limited.headers["Retry-After"]


def test_pairing_redeem_grants_access_and_revoke_cuts_it(auth_host, monkeypatch):
    """非本机可兑换配对码,设备撤销仅限本机。"""
    host, auth = auth_host
    created = auth.create_pairing()
    _lan(monkeypatch)

    assert _post_json(
        host, "/api/auth/pairing/redeem", {"code": "AAAA-AAAA", "name": "phone"}
    ).status == 401
    response = _post_json(
        host, "/api/auth/pairing/redeem", {"code": created["code"], "name": "phone"}
    )
    assert response.status == 200
    payload = json.loads(response.body)
    token = payload["token"]
    assert _get_auth(host, "/api/tasks", token).status == 403
    assert _get_auth(host, "/api/session", token).status == 200

    again = _post_json(
        host, "/api/auth/pairing/redeem", {"code": created["code"], "name": "tablet"}
    )
    assert again.status == 401

    assert _get_auth(host, "/api/auth/devices", token).status == 403
    devices = auth.list_devices()
    assert len(devices) == 1
    assert devices[0]["name"] == "phone"
    revoked = _post_json(
        host, f"/api/auth/devices/{devices[0]['id']}/revoke", {}, token=token
    )
    assert revoked.status == 403

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: True)
    revoked = _post_json(
        host, f"/api/auth/devices/{devices[0]['id']}/revoke", {}, token=token
    )
    assert revoked.status == 200
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    assert _get_auth(host, "/api/games", token).status == 401


def test_authenticated_remote_api_allowlist_and_denials(auth_host, monkeypatch):
    """白名单端点可真实访问,其余管理端点统一返回 403。"""
    host, auth = auth_host
    auth.set_password("secret123")
    _lan(monkeypatch)
    login = _post_json(host, "/api/auth/login", {"password": "secret123"})
    assert login.status == 200
    token = _token_from(login)

    for path in (
        "/api/session", "/api/auth/status", "/api/apps", "/api/games", "/api/games/tskx/view",
    ):
        for method in ("GET", "HEAD"):
            response = raw(host, method, path, headers=_headers(host, token))
            assert response.status == 200, (method, path, response.status)
            if method == "HEAD":
                assert response.body == b""

    # 汉化取词是观看侧能力:已认证的局域网设备不再被「远程只读」挡住。
    for method in ("GET", "HEAD"):
        response = raw(
            host, method,
            "/api/translations/fetch?url=https%3A%2F%2Fexample.invalid%2Fx",
            headers=_headers(host, token),
        )
        assert response.status != 403, (method, response.status)

    denied = (
        ("GET", "/api/settings", None),
        ("POST", "/api/settings", {"downloadWorkers": 4}),
        ("POST", "/api/auth/password", {"password": "newpass2"}),
        ("GET", "/api/auth/pairing", None),
        ("POST", "/api/auth/pairing", {}),
        ("GET", "/api/auth/devices", None),
        ("POST", "/api/auth/devices/unknown/revoke", {}),
        ("GET", "/api/tasks", None),
        ("POST", "/api/tasks", {"game": "tskx"}),
        ("GET", "/api/update/games", None),
        ("POST", "/api/update/games/tskx/apply", {"confirm": "tskx"}),
        ("GET", "/api/update/app", None),
        ("GET", "/api/plugins", None),
        ("GET", "/api/logs/tail", None),
        ("POST", "/api/diagnostics", {}),
        ("GET", "/api/panel/info", None),
        ("GET", "/api/panel/qr.svg", None),
        ("POST", "/api/instance/activate", {}),
        ("POST", "/api/verify", {"game": "tskx"}),
        ("POST", "/api/games/tskx/uninstall", {"confirm": "tskx"}),
        ("POST", "/api/apps/tskx/install", {}),
        ("POST", "/api/import/scan", {"game": "tskx", "path": "package.zip"}),
        ("POST", "/api/import/pick", {"kind": "zip"}),
        ("POST", "/api/games/tskx/view", {}),
        ("GET", "/api/games/tskx/view/extra", None),
        ("GET", "/api/auth/login", None),
        ("PUT", "/api/apps", {}),
    )
    for method, path, payload in denied:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = _headers(host, token)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        response = raw(host, method, path, body=body, headers=headers)
        assert response.status == 403, (method, path, response.status)
        assert response.body.decode("utf-8") == "403 远程访问只允许查看资源\n"


def test_unauthenticated_remote_management_still_returns_401(auth_host, monkeypatch):
    """统一远程门不改变未认证请求的 401 顺序。"""
    host, _ = auth_host
    _lan(monkeypatch)
    for method, path in (
        ("GET", "/api/settings"),
        ("POST", "/api/settings"),
        ("GET", "/api/tasks"),
        ("GET", "/api/update/games"),
        ("GET", "/api/panel/info"),
        ("POST", "/api/diagnostics"),
        ("POST", "/api/instance/activate"),
    ):
        response = raw(host, method, path, body=b"{}" if method == "POST" else b"")
        assert response.status == 401, (method, path, response.status)
    for path in ("/panel", "/panel/"):
        response = get(host, path)
        assert response.status == 302
        assert response.headers["Location"].startswith("/login?next=")


def test_pairing_management_requires_auth(auth_host, monkeypatch):
    """生成配对码与设备列表都需要已认证。"""
    host, _ = auth_host
    _lan(monkeypatch)
    assert _post_json(host, "/api/auth/pairing", {}).status == 401
    assert get(host, "/api/auth/devices").status == 401
    assert _post_json(host, "/api/auth/password", {"password": "secret123"}).status == 401


def test_password_change_is_local_only_and_keeps_current_session(auth_host, monkeypatch):
    """非本机改密被拒;本机改密仍保留当前会话并使旧密码失效。"""
    host, auth = auth_host
    auth.set_password("oldpass1")
    _lan(monkeypatch)
    token = _token_from(_post_json(host, "/api/auth/login", {"password": "oldpass1"}))

    changed = _post_json(host, "/api/auth/password", {"password": "newpass2"}, token=token)
    assert changed.status == 403
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: True)
    changed = _post_json(host, "/api/auth/password", {"password": "newpass2"}, token=token)
    assert changed.status == 200
    assert _get_auth(host, "/api/tasks", token).status == 200

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    assert _post_json(host, "/api/auth/login", {"password": "oldpass1"}).status == 401
    assert _post_json(host, "/api/auth/login", {"password": "newpass2"}).status == 200


def test_status_reports_password_and_device_count(auth_host, monkeypatch):
    """状态端点不需要登录,但不泄露设备清单。"""
    host, auth = auth_host
    _lan(monkeypatch)
    doc = json.loads(get(host, "/api/auth/status").body)
    assert doc == {
        "local": False,
        "lan": False,
        "authenticated": False,
        "passwordSet": False,
    }
    auth.set_password("secret123")
    created = auth.create_pairing()
    auth.redeem_pairing(created["code"], "phone")
    doc = json.loads(get(host, "/api/auth/status").body)
    assert doc["passwordSet"] is True
    assert "deviceCount" not in doc


def test_password_change_invalidates_other_sessions(auth_host, monkeypatch):
    """改密码会清掉其他会话,只保留发起修改的当前会话。"""
    host, auth = auth_host
    auth.set_password("oldpass1")
    _lan(monkeypatch)
    first = _token_from(_post_json(host, "/api/auth/login", {"password": "oldpass1"}))
    second = _token_from(_post_json(host, "/api/auth/login", {"password": "oldpass1"}))
    assert first and second and first != second

    assert _post_json(host, "/api/auth/password", {"password": "newpass2"}, token=first).status == 403
    assert _get_auth(host, "/api/apps", first).status == 200
    assert _get_auth(host, "/api/apps", second).status == 200

    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: True)
    assert _post_json(host, "/api/auth/password", {"password": "newpass2"}, token=first).status == 200
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    assert _get_auth(host, "/api/apps", first).status == 200
    assert _get_auth(host, "/api/apps", second).status == 401


def test_auth_endpoints_reject_cross_site_origin(auth_host, monkeypatch):
    """登录与配对兑换同样拒绝外来 Origin(跨站信号)。"""
    host, auth = auth_host
    auth.set_password("secret123")
    _lan(monkeypatch)
    headers = {"Content-Type": "application/json", "Origin": "http://evil.example"}
    for path, body in (
        ("/api/auth/login", {"password": "secret123"}),
        ("/api/auth/pairing/redeem", {"code": "AAAA-AAAA"}),
    ):
        response = raw(host, "POST", path, body=json.dumps(body).encode("utf-8"), headers=headers)
        assert response.status == 403


def test_cross_site_origin_still_rejected_for_authenticated_lan(auth_host, monkeypatch):
    """非本机退出在白名单内,但跨站请求仍不能注销会话。"""
    host, auth = auth_host
    auth.set_password("secret123")
    _lan(monkeypatch)
    token = _token_from(_post_json(host, "/api/auth/login", {"password": "secret123"}))
    headers = _headers(host, token)
    headers.update({"Content-Type": "application/json", "Origin": "http://evil.example"})
    response = raw(host, "POST", "/api/auth/logout", body=b"{}", headers=headers)
    assert response.status == 403
    assert "跨站写请求被拒绝" in response.body.decode("utf-8")
    assert _get_auth(host, "/api/games", token).status == 200


def test_enabling_lan_requires_a_credential(tmp_path, repo_root):
    """没有任何凭证时不允许打开局域网,避免所有设备被 401 锁在门外。"""
    auth = AuthStore(tmp_path / "auth.json")
    settings = Settings(port=0)
    host = LibraryHost(
        tmp_path,
        repo_root / "viewer",
        games_root=repo_root / "games",
        settings_reader=lambda: settings,
        settings_applier=lambda value: value,
        auth=auth,
    )
    host.start()
    try:
        assert post(host, "/api/settings", {"lanEnabled": True}).status == 400
        auth.set_password("secret123")
        assert post(host, "/api/settings", {"lanEnabled": True}).status == 200
    finally:
        host.stop()
