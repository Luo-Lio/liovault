"""Windows 托盘常驻。

职责:托盘图标 + 两项菜单(打开主页 / 退出)。
图标与菜单走 Win32 ``Shell_NotifyIconW``(ctypes,无第三方依赖);托盘图标优先
加载 ``viewer/app/assets/brand/liovault.ico``,文件缺失或加载失败时回退到程序
化位图。

- 只在 Windows 且有交互会话时可用(:func:`available`);其它平台/Linux 走
  前台运行(served by CLI 的 ``_wait_forever``)。
- :meth:`Tray.run` 在**调用线程**跑 Win32 消息泵并阻塞到 ``request_stop``;
  菜单动作在泵线程里执行(打开主页与退出都是瞬时操作)。
- 线程安全:``request_stop`` 可从任意线程调用(``PostMessage`` 唤醒泵)。
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import math
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path

from host.netinfo import local_ipv4_addresses

__all__ = ["Tray", "available", "icon_path", "lan_urls", "message_box_yes_no"]


def available() -> bool:
    """当前平台是否支持托盘(仅 Windows)。

    Returns:
        bool: Windows 为 ``True``;服务进程仍可在其它平台前台运行。

    复杂度:
        时间/空间 O(1)。
    """
    import sys

    return sys.platform == "win32"


def icon_path() -> Path:
    """返回托盘图标文件路径(``<资源根>/viewer/app/assets/brand/liovault.ico``)。

    源码态与冻结态都由 :func:`collector.paths.resource_root` 给出根目录;图标随
    ``viewer/`` 一起打进 PyInstaller 包。

    Returns:
        Path: 图标文件路径(不保证存在,加载失败时由程序化位图兜底)。

    复杂度:
        时间/空间 O(1)。
    """
    from core.paths import resource_root

    return resource_root() / "viewer" / "app" / "assets" / "brand" / "liovault.ico"


def lan_urls(lan_enabled: bool, port: int, lan_address: str = "0.0.0.0") -> list[str]:
    """列出面板展示的访问地址(纯函数,便于测试)。

    托盘侧二维码已移除;``host/server/`` 的 ``/api/panel/info`` 与二维码
    接口仍用本函数生成公开地址。

    Args:
        lan_enabled: 局域网开关。
        port: 监听端口。
        lan_address: 局域网绑定地址;``0.0.0.0`` = 全部网卡。具体地址时
            只公布该网卡,因为服务只绑那一块。

    Returns:
        list[str]: 局域网开 → 可用的非回环 IPv4 地址 URL(默认路由所在
            网卡优先,没有则回退回环地址);关 → 只有回环地址。

    复杂度:
        时间 O(网卡数),空间 O(网卡数)。
    """
    fallback = f"http://127.0.0.1:{port}/"
    if not lan_enabled:
        return [fallback]
    urls: list[str] = []
    for address in local_ipv4_addresses(lan_address):
        url = f"http://{address}:{port}/"
        if url not in urls:
            urls.append(url)
    return urls or [fallback]


def message_box_yes_no(text: str, title: str = "LioVault") -> bool:
    """显示 Win32 是/否警告框；非 Windows 平台按确认处理。

    Args:
        text: 提示内容。
        title: 窗口标题。

    Returns:
        bool: 用户选择「是」或平台不支持提示框时为 ``True``。

    复杂度:
        时间/空间 O(1),不计用户等待时间。
    """
    import sys

    if sys.platform != "win32":
        return True
    user32 = ctypes.windll.user32
    user32.MessageBoxW.restype = ctypes.c_int
    user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
    # MB_YESNO | MB_ICONWARNING；只有 IDYES(6) 才表示确认。
    return user32.MessageBoxW(None, text, title, 0x00000004 | 0x00000030) == 6


#: ``LoadImageW`` 的图标类型与「从文件加载」标志。
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010

#: 四角星外缘与内凹转折点到中心的距离(与 ``liovault.svg`` 的 64 单位画布同比例,
#: 按 32×32 折半)。
_STAR_OUTER = 13.5
_STAR_INNER = 2.9


def _star_contains(dx: float, dy: float) -> bool:
    """判断像素是否落在四角星内(``dx``/``dy`` 为到中心的绝对偏移)。

    Args:
        dx: 水平偏移。
        dy: 垂直偏移。

    Returns:
        bool: 命中星形返回 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    if dx + dy > _STAR_OUTER:
        return False
    major, minor = max(dx, dy), min(dx, dy)
    return minor <= _STAR_INNER * (_STAR_OUTER - major) / (_STAR_OUTER - _STAR_INNER)


def _icon_bytes() -> tuple[bytes, bytes]:
    """生成 32×32 托盘兜底图标的 XOR(32bpp BGRA)与 AND(单色)位图。

    图案与 ``assets/brand/liovault.svg`` 同源:深色底 + 琥珀色圆环 + 米白四角星。
    品牌 ico 加载失败时用它兜底。

    Returns:
        tuple[bytes, bytes]: ``(xor_bits, and_bits)``;AND 全零 = 整图不透明。

    复杂度:
        时间/空间 O(32*32)。
    """
    size = 32
    bg = (0x0e, 0x10, 0x12, 0xff)      # BGRA #12100e
    ring = (0x3c, 0xa4, 0xe9, 0xff)    # BGRA #e9a43c
    star = (0xe4, 0xef, 0xf5, 0xff)    # BGRA #f5efe4
    pixels: list[tuple[int, int, int, int]] = []
    cx = (size - 1) / 2
    for y in range(size):
        for x in range(size):
            dx = abs(x - cx)
            dy = abs(y - cx)
            distance = math.hypot(x - cx, y - cx)
            if _star_contains(dx, dy):
                pixels.append(star)
            elif abs(distance - 10.5) <= 1.0:
                pixels.append(ring)
            else:
                pixels.append(bg)
    xor = b"".join(bytes(pixel) for pixel in pixels)
    and_bits = bytes(size * size // 8)  # 全 0:不透明
    return xor, and_bits


def _load_tray_icon(user32) -> int:
    """加载托盘图标:优先品牌 ico,失败时回退到程序化位图。

    Args:
        user32: 已声明 ``LoadImageW``/``CreateIcon`` 签名的 user32 句柄。

    Returns:
        int: 图标句柄;两种方式都失败时为 0(调用方再退到系统默认图标)。

    复杂度:
        时间/空间 O(1)(文件读取由系统完成);程序化路径 O(32*32)。
    """
    path = icon_path()
    if path.is_file():
        hicon = user32.LoadImageW(
            None, str(path), _IMAGE_ICON, 0, 0, _LR_LOADFROMFILE
        )
        if hicon:
            return hicon
    xor_bits, and_bits = _icon_bytes()
    return user32.CreateIcon(None, 32, 32, 1, 32, and_bits, xor_bits)


class Tray:
    """Win32 托盘图标与菜单(一个实例一个图标;``run`` 阻塞到退出)。

    Args:
        url: 主访问地址(「打开主页」使用)。
        on_open: 「打开主页」回调(缺省 ``webbrowser.open``)。
        on_quit: 「退出」回调(缺省 ``request_stop`` 后由 ``run`` 返回)。
        confirm_quit: 退出前确认回调；返回 ``False`` 时取消退出。
    """

    #: 托盘回调消息(应用自定义区间)。
    _WM_TRAY = 0x8000 + 1  # WM_APP + 1
    _WM_STOP = 0x8000 + 2

    _MI_OPEN = 1001
    _MI_QUIT = 1004

    def __init__(
        self,
        url: str,
        *,
        on_open: Callable[[str], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        confirm_quit: Callable[[], bool] | None = None,
    ) -> None:
        """登记参数;图标与窗口在 :meth:`run` 里创建(同线程约束)。"""
        self._url = url
        self._on_open = on_open or (lambda target: webbrowser.open(target))
        self._on_quit = on_quit
        self._confirm_quit = confirm_quit
        self._hwnd: int = 0
        self._stopped = threading.Event()

    # --- 生命周期 ---------------------------------------------------------

    def run(self) -> None:
        """跑 Win32 消息泵,阻塞到 :meth:`request_stop` 或菜单「退出」。

        Returns:
            None

        Raises:
            OSError: 窗口/图标创建失败(调用方决定是否降级为前台运行)。

        复杂度:
            时间 O(消息数),空间 O(1)。
        """
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32
        self._user32, self._shell32 = user32, shell32

        # 64 位句柄不能走 ctypes 缺省的 c_int restype(会截断),逐一声明。
        kernel32.GetModuleHandleW.restype = wt.HINSTANCE
        kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        user32.CreateWindowExW.restype = wt.HWND
        user32.CreateWindowExW.argtypes = [
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wt.HWND, ctypes.c_void_p, wt.HINSTANCE, ctypes.c_void_p,
        ]
        user32.CreateIcon.restype = wt.HICON
        user32.CreateIcon.argtypes = [
            wt.HINSTANCE, ctypes.c_int, ctypes.c_int, wt.BYTE, wt.BYTE,
            ctypes.c_char_p, ctypes.c_char_p,
        ]
        user32.LoadIconW.restype = wt.HICON
        user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
        user32.LoadImageW.restype = wt.HANDLE
        user32.LoadImageW.argtypes = [
            wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT,
        ]
        # 窗口过程要原样回传给 DefWindowProcW;不声明 argtypes 时 ctypes 会把
        # 8 字节的 LPARAM 按 c_int 转换,消息一带指针就抛 OverflowError。
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]

        # WNDCLASSW 在 ctypes.wintypes 之外的版本差异大,这里按 SDK 手写
        # (win32: UINT style; WNDPROC; cbClsExtra; cbWndExtra; HINSTANCE;
        #  HICON; HCURSOR; HBRUSH; LPCWSTR; LPCWSTR)。
        class _WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", wt.UINT),
                ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON),
                ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR),
            ]

        class_name = "DsvTrayWnd"
        wndproc = ctypes.WINFUNCTYPE(
            ctypes.c_longlong, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
        )(self._wnd_proc)
        self._wndproc_ref = wndproc  # 保活:结构体只存指针,回调对象必须常驻
        wndclass = _WNDCLASSW()
        wndclass.lpfnWndProc = ctypes.cast(wndproc, ctypes.c_void_p)
        wndclass.lpszClassName = class_name
        wndclass.hInstance = kernel32.GetModuleHandleW(None)
        if not user32.RegisterClassW(ctypes.byref(wndclass)):
            raise OSError("RegisterClassW 失败")
        self._hwnd = user32.CreateWindowExW(
            0, class_name, "LioVault", 0, 0, 0, 0, 0, None, None, wndclass.hInstance, None
        )
        if not self._hwnd:
            raise OSError("CreateWindowExW 失败")

        hicon = _load_tray_icon(user32)
        if not hicon:
            hicon = user32.LoadIconW(None, 32512)  # IDI_APPLICATION 兜底

        notify = self._notify_data(self._hwnd, hicon, "LioVault")
        if not shell32.Shell_NotifyIconW(0x0, ctypes.byref(notify)):  # NIM_ADD
            raise OSError("Shell_NotifyIconW 失败")
        try:
            message = wt.MSG()
            while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        finally:
            shell32.Shell_NotifyIconW(0x2, ctypes.byref(notify))  # NIM_DELETE
            user32.DestroyWindow(self._hwnd)
            self._stopped.set()

    def request_stop(self) -> None:
        """请求退出(任意线程):向泵投递停止消息;未启动时只置标志。"""
        self._stopped.set()
        if self._hwnd:
            self._user32.PostMessageW(self._hwnd, self._WM_STOP, 0, 0)

    # --- 内部:消息与菜单 ---------------------------------------------------

    def _notify_data(self, hwnd: int, hicon: int, tip: str):
        """构造 ``NOTIFYICONDATAW``(回调消息 + 提示文本)。"""

        class _NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.UINT), ("hWnd", wt.HWND), ("uID", wt.UINT),
                ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
                ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD),
                ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
            ]

        data = _NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        data.hWnd = hwnd
        data.uID = 1
        data.uFlags = 0x1 | 0x2 | 0x4  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = self._WM_TRAY
        data.hIcon = hicon
        data.szTip = tip[:127]
        return data

    def _wnd_proc(self, hwnd, message, wparam, lparam):
        """窗口过程:托盘点击弹菜单;停止消息退出泵。"""
        user32 = ctypes.windll.user32
        if message == self._WM_TRAY:
            event = lparam & 0xFFFF
            if event in (0x0201, 0x0204, 0x0202, 0x0205):  # L/R BUTTON DOWN/UP
                self._show_menu(hwnd)
            return 0
        if message == self._WM_STOP:
            user32.PostQuitMessage(0)
            return 0
        if message == 0x0010:  # WM_CLOSE
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _show_menu(self, hwnd: int) -> None:
        """在托盘位置弹出上下文菜单(同步 TrackPopupMenu)。"""
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, 0, self._MI_OPEN, "打开主页")
        user32.AppendMenuW(menu, 0, self._MI_QUIT, "退出")
        user32.SetForegroundWindow(hwnd)
        point = wt.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        # TPM_RETURNCMD:选择以返回值交付,统一走一个分发点(便于测试注入)。
        choice = user32.TrackPopupMenu(
            menu, 0x0100 | 0x0002, point.x, point.y, 0, hwnd, None
        )
        user32.DestroyMenu(menu)
        self._dispatch(choice)

    def _dispatch(self, choice: int) -> None:
        """执行菜单选择(泵线程);未知选择忽略。"""
        if choice == self._MI_OPEN:
            self._on_open(self._url)
        elif choice == self._MI_QUIT:
            if self._confirm_quit is not None:
                try:
                    if not self._confirm_quit():
                        return
                except Exception:
                    return
            if self._on_quit is not None:
                with contextlib.suppress(Exception):
                    self._on_quit()
            self.request_stop()
