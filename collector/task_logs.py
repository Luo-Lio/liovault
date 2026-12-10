"""内存任务时间线，按任务与行数双重限制保留。"""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime

MAX_LINES_PER_TASK = 300
MAX_TASKS = 50


class TaskLogStore:
    """线程安全的任务时间线存储，任务绑定状态按线程隔离。"""

    def __init__(self) -> None:
        """初始化有界任务映射、互斥锁和线程本地绑定。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self._logs: dict[str, deque[str]] = {}
        self._lock = threading.Lock()
        self._local = threading.local()

    def begin(self, task_id: str) -> None:
        """为当前线程绑定任务，并确保任务时间线已登记。

        Args:
            task_id: 任务 id。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            self._ensure_task(task_id)
        self._local.task_id = task_id

    def end(self) -> None:
        """解除当前线程的任务绑定。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        if hasattr(self._local, "task_id"):
            del self._local.task_id

    def append(self, task_id: str, line: str) -> None:
        """为任务追加一条带本地时分秒的时间线记录。

        Args:
            task_id: 任务 id。
            line: 时间线文本；换行符会折叠为空格，保证一条记录占一行。

        Returns:
            None

        复杂度:
            时间 O(文本长度)，空间 O(文本长度)。
        """
        text = str(line).replace("\r", " ").replace("\n", " ")
        timestamp = datetime.now().astimezone().strftime("%H:%M:%S")
        with self._lock:
            self._ensure_task(task_id).append(f"{timestamp} {text}")

    def lines(self, task_id: str) -> list[str]:
        """返回任务时间线副本；未知任务返回空列表。

        Args:
            task_id: 任务 id。

        Returns:
            list[str]: 时间线行副本。

        复杂度:
            时间/空间 O(任务保留行数)。
        """
        with self._lock:
            entries = self._logs.get(task_id)
            return list(entries) if entries is not None else []

    def has(self, task_id: str) -> bool:
        """判断任务是否仍在最多 50 个任务的保留窗口内。

        Args:
            task_id: 任务 id。

        Returns:
            bool: 任务仍保留时为 ``True``。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            return task_id in self._logs

    def current(self) -> str | None:
        """返回当前线程绑定的任务 id；尚未绑定时返回 ``None``。

        Returns:
            str | None: 当前线程的任务 id。

        复杂度:
            时间/空间 O(1)。
        """
        return getattr(self._local, "task_id", None)

    def _ensure_task(self, task_id: str) -> deque[str]:
        """取出任务缓冲，必要时淘汰最早登记的任务。

        Args:
            task_id: 任务 id。

        Returns:
            deque[str]: 有界任务缓冲。

        复杂度:
            时间/空间 O(1)。
        """
        entries = self._logs.get(task_id)
        if entries is not None:
            return entries
        if len(self._logs) >= MAX_TASKS:
            self._logs.pop(next(iter(self._logs)))
        entries = deque(maxlen=MAX_LINES_PER_TASK)
        self._logs[task_id] = entries
        return entries
