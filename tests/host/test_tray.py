"""托盘用例:菜单、分发、图标加载与平台门控。

真实的托盘消息泵依赖桌面会话,不做自动化;这里测纯逻辑与可注入的分发。
"""

import sys
from types import SimpleNamespace

import pytest

from host import tray as tray_module
from host.tray import Tray, _icon_bytes, available, icon_path


def test_available_is_windows_only():
    """平台门控:仅 Windows 报可用(其余平台走前台运行)。"""
    assert available() is (sys.platform == "win32")


def test_message_box_yes_no_defaults_to_yes_off_windows(monkeypatch):
    """非 Windows 平台没有原生提示框，确认函数按允许退出处理。"""
    monkeypatch.setattr(sys, "platform", "linux")
    assert tray_module.message_box_yes_no("退出?") is True


@pytest.mark.parametrize("result,expected", [(6, True), (7, False)])
def test_message_box_yes_no_uses_win32_warning_flags(monkeypatch, result, expected):
    """Win32 确认框仅把 IDYES 识别为同意，并组合警告图标与是/否按钮。"""
    calls = []

    class _MessageBox:
        restype = None
        argtypes = None

        def __call__(self, hwnd, text, title, flags):
            calls.append((hwnd, text, title, flags))
            return result

    user32 = SimpleNamespace(MessageBoxW=_MessageBox())
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        tray_module.ctypes,
        "windll",
        SimpleNamespace(user32=user32),
        raising=False,
    )

    assert tray_module.message_box_yes_no("还有设备?", "退出确认") is expected
    assert calls == [(None, "还有设备?", "退出确认", 0x34)]


def test_icon_path_points_to_brand_asset():
    """托盘图标固定读 viewer 品牌目录下的 liovault.ico。"""
    path = icon_path()
    assert path.as_posix().endswith("/viewer/app/assets/brand/liovault.ico")
    assert path.is_file()


def test_icon_bitmaps_are_wellformed():
    """兜底位图尺寸与配色:深色底、琥珀圆环、米白星。"""
    xor, and_bits = _icon_bytes()
    assert len(xor) == 32 * 32 * 4
    assert len(and_bits) == 32 * 32 // 8
    assert and_bits == bytes(len(and_bits))  # 全不透明

    def pixel(x, y):
        offset = (y * 32 + x) * 4
        return xor[offset:offset + 4]

    assert pixel(16, 16) == b"\xe4\xef\xf5\xff"   # BGRA #f5efe4 星
    assert pixel(23, 23) == b"\x3c\xa4\xe9\xff"   # BGRA #e9a43c 环
    assert pixel(1, 1) == b"\x0e\x10\x12\xff"     # BGRA #12100e 底


class _FakeIconApi:
    """记录 LoadImageW/CreateIcon 调用的假 user32。"""

    def __init__(self, load_result: int = 0) -> None:
        self.load_result = load_result
        self.load_calls: list[tuple] = []
        self.create_calls: list[tuple] = []

    def LoadImageW(self, *args):
        self.load_calls.append(args)
        return self.load_result

    def CreateIcon(self, *args):
        self.create_calls.append(args)
        return 55


def test_load_tray_icon_prefers_brand_file(monkeypatch, tmp_path):
    """品牌 ico 存在且加载成功时直接使用，不再走程序化位图。"""
    ico = tmp_path / "liovault.ico"
    ico.write_bytes(b"fake ico")
    monkeypatch.setattr(tray_module, "icon_path", lambda: ico)
    api = _FakeIconApi(load_result=77)

    assert tray_module._load_tray_icon(api) == 77
    assert api.load_calls == [(None, str(ico), 1, 0, 0, 0x10)]
    assert api.create_calls == []


def test_load_tray_icon_falls_back_when_file_missing(monkeypatch, tmp_path):
    """ico 不存在时不调用 LoadImageW，直接生成程序化位图。"""
    monkeypatch.setattr(tray_module, "icon_path", lambda: tmp_path / "missing.ico")
    api = _FakeIconApi(load_result=77)

    assert tray_module._load_tray_icon(api) == 55
    assert api.load_calls == []
    assert len(api.create_calls) == 1
    args = api.create_calls[0]
    assert args[:5] == (None, 32, 32, 1, 32)
    assert len(args[5]) == 32 * 32 // 8
    assert len(args[6]) == 32 * 32 * 4


def test_load_tray_icon_falls_back_when_loadimage_fails(monkeypatch, tmp_path):
    """文件存在但 LoadImageW 返回 0 时仍回退到程序化位图。"""
    ico = tmp_path / "liovault.ico"
    ico.write_bytes(b"fake ico")
    monkeypatch.setattr(tray_module, "icon_path", lambda: ico)
    api = _FakeIconApi(load_result=0)

    assert tray_module._load_tray_icon(api) == 55
    assert len(api.load_calls) == 1
    assert len(api.create_calls) == 1


class _FakeMenuApi:
    """记录菜单项与 TrackPopupMenu 参数的假 user32。"""

    def __init__(self) -> None:
        self.appended: list[tuple] = []
        self.destroyed: list[int] = []

    def CreatePopupMenu(self):
        return 41

    def AppendMenuW(self, menu, flags, item_id, text):
        self.appended.append((menu, flags, item_id, text))
        return True

    def SetForegroundWindow(self, hwnd):
        return True

    def GetCursorPos(self, point_ref):
        return True

    def TrackPopupMenu(self, menu, flags, x, y, reserved, hwnd, rect):
        return 0

    def DestroyMenu(self, menu):
        self.destroyed.append(menu)
        return True


def _recording_tray(**kwargs):
    """构造记录动作的 Tray(不跑消息泵,只测分发)。"""
    calls = []
    tray = Tray(
        "http://127.0.0.1:8765/",
        on_open=lambda url: calls.append(("open", url)),
        on_quit=kwargs.pop("on_quit", None) or (lambda: calls.append(("quit",))),
        confirm_quit=kwargs.pop("confirm_quit", None),
    )
    return tray, calls


def test_menu_contains_only_open_and_quit(monkeypatch):
    """菜单只有「打开主页」与「退出」，没有复制地址、二维码或分隔线。"""
    api = _FakeMenuApi()
    monkeypatch.setattr(
        tray_module.ctypes,
        "windll",
        SimpleNamespace(user32=api),
        raising=False,
    )
    tray, calls = _recording_tray()

    tray._show_menu(1)

    assert api.appended == [
        (41, 0, Tray._MI_OPEN, "打开主页"),
        (41, 0, Tray._MI_QUIT, "退出"),
    ]
    assert api.destroyed == [41]
    assert calls == []
    assert Tray._MI_OPEN == 1001
    assert Tray._MI_QUIT == 1004
    assert not hasattr(Tray, "_MI_COPY")
    assert not hasattr(Tray, "_MI_QR")


def test_menu_dispatch_open():
    """「打开主页」把主地址传给回调。"""
    tray, calls = _recording_tray()
    tray._dispatch(Tray._MI_OPEN)
    assert calls == [("open", "http://127.0.0.1:8765/")]


def test_menu_dispatch_quit_invokes_callback_and_stops():
    """退出:先回调再请求停止(未启动泵时只置标志,不抛)。"""
    tray, calls = _recording_tray()
    tray._dispatch(Tray._MI_QUIT)
    assert calls == [("quit",)]
    assert tray._stopped.is_set()


def test_menu_dispatch_quit_cancelled_by_confirmation_does_not_exit():
    """退出确认返回 False 时不调用退出回调，也不请求停止。"""
    tray, calls = _recording_tray(confirm_quit=lambda: False)
    tray._dispatch(Tray._MI_QUIT)
    assert calls == []
    assert not tray._stopped.is_set()


def test_menu_dispatch_unknown_is_ignored():
    """未知菜单 id(取消、已移除的复制/二维码 id)静默忽略。"""
    tray, calls = _recording_tray()
    for choice in (0, 1002, 1003, 9999):
        tray._dispatch(choice)
    assert calls == []


def test_lan_urls_keeps_shared_order_and_falls_back(monkeypatch):
    """局域网开启时按共享选择器顺序建 URL;无地址或关闭时用回环。"""
    seen = []
    monkeypatch.setattr(
        tray_module,
        "local_ipv4_addresses",
        lambda address: seen.append(address) or ["192.168.31.33", "10.0.0.3"],
    )
    assert tray_module.lan_urls(True, 10721) == [
        "http://192.168.31.33:10721/",
        "http://10.0.0.3:10721/",
    ]
    assert seen == ["0.0.0.0"]
    assert tray_module.lan_urls(False, 10721) == ["http://127.0.0.1:10721/"]

    monkeypatch.setattr(tray_module, "local_ipv4_addresses", lambda address: [])
    assert tray_module.lan_urls(True, 10721) == ["http://127.0.0.1:10721/"]


def test_lan_urls_passes_configured_bind_address(monkeypatch):
    """显式绑定地址原样交给共享选择器，不自行展开全部网卡。"""
    seen = []

    def fake(address):
        seen.append(address)
        return [address]

    monkeypatch.setattr(tray_module, "local_ipv4_addresses", fake)
    assert tray_module.lan_urls(True, 10721, "192.168.188.3") == [
        "http://192.168.188.3:10721/"
    ]
    assert seen == ["192.168.188.3"]
