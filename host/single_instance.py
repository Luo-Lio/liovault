"""单实例互斥与回环 HTTP 唤起。"""

from __future__ import annotations

import hashlib
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO

from host.settings import settings_path

__all__ = ["SingleInstance", "activate_existing"]

_ERROR_ALREADY_EXISTS = 183


def _default_mutex_name() -> str:
    """按用户数据目录生成稳定且互不干扰的 Windows 互斥量名。

    Returns:
        str: 由规范化目录摘要构成的 ``Local`` 命名空间名称。

    复杂度:
        时间 O(路径长度),空间 O(1)。
    """
    directory = Path(settings_path().parent).expanduser()
    normalized = os.path.normcase(os.path.realpath(directory)).casefold()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"Local\\LioVault-{digest}"


class SingleInstance:
    """持有一个进程级互斥量或非阻塞文件锁。"""

    def __init__(self, name: str | None = None) -> None:
        """登记可选的互斥量身份；缺省身份绑定到当前用户数据目录。

        Args:
            name: 自定义互斥身份；``None`` 时按 ``settings_path()`` 派生。

        Returns:
            None.
        """
        self._custom_name = name
        self._name = name or _default_mutex_name()
        self._lock = threading.Lock()
        self._handle: Any = None
        self._lock_file: BinaryIO | None = None
        self._acquired = False

    def acquire(self) -> bool:
        """尝试非阻塞取得互斥量，已有持有者或系统调用失败时返回 False。

        Returns:
            bool: 本实例取得锁时为 ``True``。

        复杂度:
            时间/空间 O(1),文件系统创建目录除外。
        """
        with self._lock:
            if self._acquired:
                return False
            if os.name == "nt":
                return self._acquire_windows()
            return self._acquire_file()

    def _acquire_windows(self) -> bool:
        """取得命名 Windows 互斥量，检测到既有对象时关闭临时句柄。

        Returns:
            bool: 创建并持有互斥量时为 ``True``。

        复杂度:
            时间/空间 O(1)。
        """
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, 1, self._name)
        if not handle:
            return False
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        self._acquired = True
        return True

    def _acquire_file(self) -> bool:
        """在用户数据目录创建并非阻塞锁定文件。

        Returns:
            bool: 文件锁取得成功时为 ``True``。

        复杂度:
            时间/空间 O(1),文件系统操作除外。
        """
        import fcntl

        directory = Path(settings_path()).parent
        if self._custom_name:
            suffix = hashlib.sha256(self._custom_name.encode("utf-8")).hexdigest()[:16]
            path = directory / f"liovault-{suffix}.lock"
        else:
            path = directory / "liovault.lock"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 锁句柄必须跨调用存活,flock 绑定在打开的文件描述上。
            handle = open(path, "a+b")  # noqa: SIM115
        except OSError:
            return False
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            handle.close()
            return False
        self._lock_file = handle
        self._acquired = True
        return True

    def release(self) -> None:
        """释放当前持有的互斥资源；未持有时不执行操作。

        Returns:
            None.

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            if not self._acquired:
                return
            handle, self._handle = self._handle, None
            lock_file, self._lock_file = self._lock_file, None
            self._acquired = False
        if handle is not None:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(handle)
        if lock_file is not None:
            import fcntl

            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()


def activate_existing(
    ports: list[int], *, opener=None, timeout: float = 2.0
) -> bool:
    """依次向候选回环端口发送无代理 POST，任一 HTTP 200 即视为唤起成功。

    Args:
        ports: 按优先顺序尝试的本机服务端口。
        opener: 可选 urllib opener，供调用方注入或测试替身。
        timeout: 单次请求的超时秒数，缺省为两秒。

    Returns:
        bool: 任一端口返回 HTTP 200 时为 ``True``。

    复杂度:
        时间 O(端口数 × timeout),空间 O(1)。
    """
    client = (
        opener
        if opener is not None
        else urllib.request.build_opener(urllib.request.ProxyHandler({}))
    )
    for port in ports:
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            continue
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/instance/activate",
            data=b"",
            headers={"Content-Length": "0"},
            method="POST",
        )
        try:
            response = client.open(request, timeout=timeout)
            try:
                status = response.getcode()
            finally:
                response.close()
        except (OSError, urllib.error.URLError, TimeoutError, ValueError):
            continue
        if status == 200:
            return True
    return False
