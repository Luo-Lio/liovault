"""同一游戏采集任务的进程内与跨进程互斥锁。"""

from __future__ import annotations

import contextlib
import hashlib
import os
import threading
from collections.abc import Iterator
from pathlib import Path

from core.library.paths import normalize_relative


class CollectionInProgressError(RuntimeError):
    """同一资源库中的该游戏已有采集任务。"""


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCK_MESSAGE = "已有任务在跑，请等待当前任务结束后再试。"


def _thread_lock_for(key: tuple[str, str]) -> threading.Lock:
    """返回进程内共享锁。"""
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


def _lock_file(handle) -> None:
    """对锁文件的首字节尝试非阻塞独占锁。"""
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise CollectionInProgressError(_LOCK_MESSAGE) from exc
        return

    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise CollectionInProgressError(_LOCK_MESSAGE) from exc


def _unlock_file(handle) -> None:
    """释放锁文件上的平台级锁。"""
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def game_collection_lock(
    library_root: str | os.PathLike[str], game: str
) -> Iterator[None]:
    """对一个游戏取得非等待式采集锁，并在退出时释放。

    锁文件保留在库根的隐藏 `.locks` 目录中。操作系统负责在进程崩溃时释放文件
    锁，因此遗留文件不会阻止后续采集。

    Args:
        library_root: 资源库根目录。
        game: 单段游戏 ID。

    Yields:
        None: 持锁期间允许执行采集。

    Raises:
        ValueError: 游戏 ID 不安全。
        CollectionInProgressError: 同一进程或其他进程已持有该游戏锁。
        OSError: 锁目录或锁文件无法创建。
    """
    safe_game = normalize_relative(game)
    if "/" in safe_game:
        raise ValueError("游戏 ID 必须是安全的单段路径")
    root = Path(library_root).resolve()
    key = (os.path.normcase(str(root)), safe_game)
    thread_lock = _thread_lock_for(key)
    if not thread_lock.acquire(blocking=False):
        raise CollectionInProgressError(_LOCK_MESSAGE)

    lock_handle = None
    try:
        lock_dir = root / ".locks"
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock_name = hashlib.sha256(safe_game.encode("utf-8")).hexdigest() + ".lock"
        lock_path = lock_dir / lock_name
        lock_handle = lock_path.open("a+b")
        if lock_handle.seek(0, os.SEEK_END) == 0:
            lock_handle.write(b"\0")
            lock_handle.flush()
        _lock_file(lock_handle)
        try:
            yield
        finally:
            _unlock_file(lock_handle)
    finally:
        if lock_handle is not None:
            lock_handle.close()
        thread_lock.release()
