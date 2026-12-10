"""单实例互斥与唤起已有服务的用例。"""

import uuid

from host import single_instance as single_instance_module
from host.single_instance import SingleInstance, activate_existing


def test_single_instance_acquires_once_and_reacquires_after_release(tmp_path, monkeypatch):
    """同一身份只允许一个持有者，释放后另一持有者可取得锁。"""
    monkeypatch.setattr(
        single_instance_module,
        "settings_path",
        lambda: tmp_path / "settings.json",
    )
    name = f"LioVault-Test-{uuid.uuid4().hex}"
    first = SingleInstance(name=name)
    second = SingleInstance(name=name)

    assert first.acquire() is True
    assert first.acquire() is False
    assert second.acquire() is False

    first.release()
    assert second.acquire() is True
    second.release()


def test_activate_existing_posts_to_ports_without_system_proxy():
    """唤起按端口顺序 POST，首个 200 即成功且每次请求超时为两秒。"""
    calls = []

    class _Response:
        def __init__(self, status):
            self.status = status

        def getcode(self):
            return self.status

        def close(self):
            return None

    class _Opener:
        def open(self, request, timeout):
            calls.append((request.full_url, request.get_method(), timeout))
            return _Response(500 if len(calls) == 1 else 200)

    assert activate_existing([10721, 8099], opener=_Opener()) is True
    assert calls == [
        ("http://127.0.0.1:10721/api/instance/activate", "POST", 2.0),
        ("http://127.0.0.1:8099/api/instance/activate", "POST", 2.0),
    ]


def test_activate_existing_returns_false_when_no_port_accepts_activation():
    """非 200 与连接错误都继续尝试，全部失败时返回 False。"""
    calls = []

    class _Response:
        def getcode(self):
            return 204

        def close(self):
            return None

    class _Opener:
        def open(self, request, timeout):
            calls.append(request.full_url)
            if len(calls) == 1:
                raise OSError("connection refused")
            return _Response()

    assert activate_existing([10001, 10002], opener=_Opener()) is False
    assert calls == [
        "http://127.0.0.1:10001/api/instance/activate",
        "http://127.0.0.1:10002/api/instance/activate",
    ]


def test_activate_existing_builds_opener_without_proxy(monkeypatch):
    """默认 opener 显式禁用系统代理，再访问回环地址。"""
    built = []

    class _Response:
        def getcode(self):
            return 200

        def close(self):
            return None

    class _Opener:
        def open(self, request, timeout):
            return _Response()

    def build_opener(*handlers):
        built.extend(handlers)
        return _Opener()

    monkeypatch.setattr(single_instance_module.urllib.request, "build_opener", build_opener)

    assert activate_existing([12345]) is True
    proxy_handlers = [
        handler
        for handler in built
        if isinstance(handler, single_instance_module.urllib.request.ProxyHandler)
    ]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {}
