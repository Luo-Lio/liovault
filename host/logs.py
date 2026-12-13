"""应用日志配置与受限尾读。"""

from __future__ import annotations

import logging
import logging.handlers
import os
import threading
import time
from collections import deque
from pathlib import Path

from core.paths import APP_DIR_NAME

LOG_FILE_NAME = "liovault.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
TAIL_MAX_BYTES = 256 * 1024
TAIL_ALL_MAX_BYTES = 512 * 1024
RECENT_MAX_LINES = 1000
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_logger_lock = threading.RLock()
_recent_lock = threading.Lock()
_recent_lines: deque[str] = deque(maxlen=RECENT_MAX_LINES)
_configured_path: Path | None = None
_managed_handlers: list[logging.Handler] = []


class _RecentHandler(logging.Handler):
    """把已格式化日志写入内存环形缓冲。"""

    def emit(self, record: logging.LogRecord) -> None:
        """格式化并保存一条日志，避免缓冲写入影响应用行为。

        Args:
            record: 当前日志记录。

        Returns:
            None

        复杂度:
            时间 O(格式化后行长)，空间 O(1)（环形缓冲已预留）。
        """
        try:
            line = self.format(record)
            with _recent_lock:
                _recent_lines.append(line)
        except Exception:
            self.handleError(record)


class _UtcFormatter(logging.Formatter):
    """使用 UTC 生成符合契约的 ISO 时间戳。"""

    converter = time.gmtime  # type: ignore[assignment]


def log_dir() -> Path:
    """返回日志目录；优先采用 ``DSV_LOG_DIR`` 覆盖路径。

    Returns:
        Path: 日志目录，不创建目录。

    复杂度:
        时间/空间 O(1)。
    """
    override = os.environ.get("DSV_LOG_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / APP_DIR_NAME
    else:
        root = Path.home() / ".local" / "share" / APP_DIR_NAME
    return root / "logs"


def log_path() -> Path:
    """返回主日志文件路径，不创建目录或文件。

    Returns:
        Path: ``liovault.log`` 的完整路径。

    复杂度:
        时间/空间 O(1)。
    """
    return log_dir() / LOG_FILE_NAME


def setup_logging(
    path: str | os.PathLike[str] | None = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """配置 ``dsv`` logger 的轮转文件与内存 handler，重复调用不叠加。

    Args:
        path: 可选日志文件路径；省略时使用 :func:`log_path`。
        level: logger 的最低记录级别。

    Returns:
        logging.Logger: 根 logger ``dsv``。

    Raises:
        OSError: 创建日志目录或打开日志文件失败。

    复杂度:
        时间/空间 O(1)，不含日志文件写入。
    """
    global _configured_path, _managed_handlers

    destination = Path(path) if path is not None else log_path()
    destination = destination.expanduser().resolve()
    with _logger_lock:
        logger = logging.getLogger("dsv")
        managed = [handler for handler in logger.handlers if getattr(handler, "_dsv_managed", False)]
        if managed and _configured_path == destination:
            logger.setLevel(level)
            return logger

        for handler in managed:
            logger.removeHandler(handler)
            handler.close()
        destination.parent.mkdir(parents=True, exist_ok=True)
        formatter = _UtcFormatter(LOG_FORMAT, datefmt=LOG_DATE_FORMAT)
        handlers: list[logging.Handler] = []
        existing_file = any(
            isinstance(handler, logging.FileHandler)
            and Path(handler.baseFilename).resolve() == destination
            for handler in logger.handlers
        )
        if not existing_file:
            handlers.append(
                logging.handlers.RotatingFileHandler(
                    destination,
                    maxBytes=LOG_MAX_BYTES,
                    backupCount=LOG_BACKUP_COUNT,
                    encoding="utf-8",
                )
            )
        if not any(isinstance(handler, _RecentHandler) for handler in logger.handlers):
            handlers.append(_RecentHandler())
        for handler in handlers:
            handler.setFormatter(formatter)
            handler._dsv_managed = True  # type: ignore[attr-defined]
            logger.addHandler(handler)
        logger.setLevel(level)
        logger.propagate = False
        _configured_path = destination
        _managed_handlers = handlers
        return logger


def get_logger(name: str) -> logging.Logger:
    """返回 ``dsv`` 命名空间内的 logger。

    Args:
        name: 子模块名；可传 ``host`` 或完整的 ``dsv.host``。

    Returns:
        logging.Logger: 根为 ``dsv`` 的 logger。

    复杂度:
        时间/空间 O(1)。
    """
    if name == "dsv" or name.startswith("dsv."):
        logger_name = name
    else:
        logger_name = f"dsv.{name}" if name else "dsv"
    return logging.getLogger(logger_name)


def tail(limit: int = 200, path: str | os.PathLike[str] | None = None) -> list[str]:
    """仅读取文件末尾最多 256 KiB，并返回最后 ``limit`` 行。

    Args:
        limit: 返回行数；非正整数或布尔值返回空列表。
        path: 可选日志文件路径；省略时使用 :func:`log_path`。

    Returns:
        list[str]: 文件末尾的完整文本行；文件不存在时为空列表。

    复杂度:
        时间/空间 O(min(文件大小, 256 KiB))。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    file = Path(path) if path is not None else log_path()
    try:
        with file.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            start = max(0, size - TAIL_MAX_BYTES)
            handle.seek(start, os.SEEK_SET)
            data = handle.read(size - start)
    except OSError:
        return []
    if start:
        # The first buffer fragment can begin mid-line; discard it without reading
        # any bytes older than the fixed tail window.
        first_newline = data.find(b"\n")
        data = data[first_newline + 1 :] if first_newline >= 0 else b""
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[-limit:]


def _tail_bytes(file: Path, budget: int) -> bytes:
    """读取文件末尾至多 ``budget`` 字节并丢弃不完整的首行。"""
    with file.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        start = max(0, size - budget)
        handle.seek(start, os.SEEK_SET)
        data = handle.read(size - start)
    if start:
        first_newline = data.find(b"\n")
        data = data[first_newline + 1 :] if first_newline >= 0 else b""
    return data


def tail_all(limit: int = 200, path: str | os.PathLike[str] | None = None) -> list[str]:
    """连同轮转备份按时间顺序返回最后 ``limit`` 行。

    诊断包要能看到上一次运行留下的日志,只读主文件尾巴会在刚重启时
    只剩启动行。备份按 ``.3``、``.2``、``.1``、主文件的顺序拼接,
    总字节预算从最新文件往回吃。

    Args:
        limit: 返回行数;非正整数或布尔值返回空列表。
        path: 主日志文件路径;省略时使用 :func:`log_path`。

    Returns:
        list[str]: 按时间顺序的完整文本行;全部文件不存在时为空列表。

    复杂度:
        时间/空间 O(min(全部日志大小, TAIL_ALL_MAX_BYTES))。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    main = Path(path) if path is not None else log_path()
    files = [main.with_name(main.name + f".{index}") for index in range(LOG_BACKUP_COUNT, 0, -1)]
    files.append(main)
    budget = TAIL_ALL_MAX_BYTES
    segments: list[bytes] = []
    for file in reversed(files):
        if budget <= 0:
            break
        if not file.is_file():
            continue
        try:
            data = _tail_bytes(file, budget)
        except OSError:
            continue
        budget -= len(data)
        segments.append(data)
    segments.reverse()
    lines: list[str] = []
    for data in segments:
        lines.extend(data.decode("utf-8", errors="replace").splitlines())
    return lines[-limit:]


def recent(limit: int = 200) -> list[str]:
    """返回内存缓冲中的最后 ``limit`` 行，不访问日志文件。

    Args:
        limit: 返回行数；非正整数或布尔值返回空列表。

    Returns:
        list[str]: 内存环形缓冲末尾的日志行。

    复杂度:
        时间/空间 O(min(limit, 缓冲行数))。
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        return []
    with _recent_lock:
        lines = list(_recent_lines)
    return lines[-limit:]


def reset_for_tests() -> None:
    """关闭本模块安装的 handler，并清空配置状态与内存缓冲。

    Returns:
        None

    复杂度:
        时间 O(handler 数 + 缓冲行数)，空间 O(1)。
    """
    global _configured_path, _managed_handlers

    with _logger_lock:
        logger = logging.getLogger("dsv")
        for handler in list(logger.handlers):
            if getattr(handler, "_dsv_managed", False):
                logger.removeHandler(handler)
                handler.close()
        _managed_handlers = []
        _configured_path = None
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
        with _recent_lock:
            _recent_lines.clear()
