"""任务落盘日志("重启后标记中断")。

任务管理器把**每次状态变更**追加到用户数据目录的 ``tasks.jsonl``(一行一个
JSON 快照,取 ``TaskRecord.to_wire()`` 形状)。服务启动时 :func:`load_journal`
把它读回来:上一进程留下的 ``pending/running`` 任务一律改标 ``failed``,
error 固定为 ``"服务重启,任务中断"`` —— 进程没了线程就没了,不假装还在跑。
终态记录原样保留(任务面板重启后还能看到历史)。

写失败(磁盘满/权限)只忽略:日志是尽力而为的辅助,不能拖垮采集本身。
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.fsutil import atomic_write_text
from core.paths import APP_DIR_NAME

#: 日志文件名。
JOURNAL_NAME = "tasks.jsonl"

#: 重启时对非终态任务写入的失败原因。
INTERRUPTED_MESSAGE = "服务重启,任务中断"

#: 非终态(重启时需要标记中断的)。
OPEN_STATES = ("pending", "running")

#: 可清理的终态(与 :class:`collector.tasks.TaskState` 的线上字符串一致)。
TERMINAL_STATES = ("done", "failed", "cancelled")

#: 历史记录里两种时间戳键名(新记录写 ``ended_at``,旧版本写 ``endedAt``)。
_TIMESTAMP_KEYS = ("ended_at", "endedAt", "started_at", "startedAt")


def _record_timestamp(doc: dict[str, Any]) -> float | None:
    """取一条历史记录的时间戳(优先结束时间,回退开始时间)。

    Args:
        doc: ``load_journal`` 读回的线上形状快照。

    Returns:
        float | None: UTC 时间戳;没有可用时间或格式不符时为 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    for key in _TIMESTAMP_KEYS:
        raw = doc.get(key)
        if not isinstance(raw, str) or not raw:
            continue
        try:
            return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            ).timestamp()
        except ValueError:
            continue
    return None


def prune_history(
    records: Sequence[dict[str, Any]],
    *,
    retention_seconds: float,
    keep_per_game: int = 0,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """按保留期清理读回的任务历史,可选保留少量过期记录。

    规则与运行中的 :meth:`collector.tasks.TaskManager.prune_finished` 一致:
    终态记录超过保留期即删。只有显式设置正数 ``keep_per_game`` 时,每个游戏
    最近的若干条过期记录才会额外保留;新鲜记录不会因条数被提前删除。非终态记录
    一律保留。时间戳缺失或损坏的记录按过期处理。

    Args:
        records: ``load_journal`` 读回的线上形状快照(启动序)。
        retention_seconds: 保留秒数(负值按 0)。
        keep_per_game: 过期后额外保留的每游戏最近终态条数(默认 0,负值按 0)。
        now: 当前时间戳;``None`` 用 :func:`time.time`(测试可注入)。

    Returns:
        list[dict[str, Any]]: 保留的记录,顺序与输入一致。

    复杂度:
        时间 O(记录数 + 每游戏排序),空间 O(保留记录数)。
    """
    keep = max(0, int(keep_per_game))
    retention = max(0.0, float(retention_seconds))
    moment = time.time() if now is None else float(now)

    terminal_positions: dict[str, list[int]] = {}
    for position, doc in enumerate(records):
        if doc.get("state") not in TERMINAL_STATES:
            continue
        game = doc.get("game")
        terminal_positions.setdefault(str(game or ""), []).append(position)

    keep_positions: set[int] = set()
    if keep > 0:
        for positions in terminal_positions.values():
            # 时间戳相同(测试里的假时间)时用原位置兜底,后出现的算更新。
            ordered = sorted(
                positions,
                key=lambda position: (_record_timestamp(records[position]) or 0.0, position),
                reverse=True,
            )
            keep_positions.update(ordered[:keep])

    kept: list[dict[str, Any]] = []
    for position, doc in enumerate(records):
        if doc.get("state") not in TERMINAL_STATES:
            kept.append(doc)
            continue
        if position in keep_positions:
            kept.append(doc)
            continue
        stamp = _record_timestamp(doc)
        if stamp is None or moment - stamp > retention:
            continue
        kept.append(doc)
    return kept


def journal_path() -> Path:
    """返回任务日志路径(平台用户数据目录;**不创建目录**)。

    Returns:
        Path: ``<用户数据>/dmm-story-vault/tasks.jsonl``。

    复杂度:
        时间/空间 O(1)。
    """
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / APP_DIR_NAME
    else:
        root = Path.home() / ".local" / "share" / APP_DIR_NAME
    return root / JOURNAL_NAME


def load_journal(path: str | Path | None = None) -> list[dict[str, Any]]:
    """读回任务历史,把上一进程的非终态任务标记为中断。

    Args:
        path: 日志路径;``None`` 用 :func:`journal_path`。

    Returns:
        list[dict[str, Any]]: ``to_wire`` 形状的任务快照(启动序);
            文件不存在或损坏行为空列表(坏行跳过,不整体失败)。

    复杂度:
        时间 O(行数 × 行长),空间 O(行数)。
    """
    file = Path(path) if path is not None else journal_path()
    if not file.is_file():
        return []
    records: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    try:
        with open(file, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue  # 坏行跳过:半行(崩溃时)不该毁掉整个历史
                # 合法行必须有字符串 id 与 state(缺任一即残行,跳过)。
                if (not isinstance(doc, dict) or not isinstance(doc.get("id"), str)
                        or not isinstance(doc.get("state"), str)):
                    continue
                if doc["id"] not in records:
                    order.append(doc["id"])
                records[doc["id"]] = doc
    except OSError:
        return []
    now = _utc_now()
    result: list[dict[str, Any]] = []
    for task_id in order:
        doc = records[task_id]
        if doc.get("state") in OPEN_STATES:
            doc = {
                **doc,
                "state": "failed",
                "error": INTERRUPTED_MESSAGE,
                "endedAt": now,
                "ended_at": now,
            }
            records[task_id] = doc
        # 旧版本只写 endedAt;新记录 to_wire 的 ended_at 在中断前是 null。
        # 界面与任务记录统一读 ended_at,缺失或为空时用 endedAt 补上。
        if not doc.get("ended_at") and isinstance(doc.get("endedAt"), str):
            doc = {**doc, "ended_at": doc["endedAt"]}
        result.append(doc)
    return result


def _utc_now() -> str:
    """当前 UTC 时间的 ISO8601 字符串(与 tasks 模块同一格式)。"""
    from core.timeutil import utc_now as _utc_now_impl

    return _utc_now_impl()


class TaskJournal:
    """把任务快照追加落盘的线程安全写端(尽力而为,失败不抛)。"""

    def __init__(self, path: str | Path | None = None) -> None:
        """登记路径与写锁(首写时建目录)。

        Args:
            path: 日志路径;``None`` 用 :func:`journal_path`。
        """
        self._path = Path(path) if path is not None else journal_path()
        self._lock = threading.Lock()

    def append(self, wire: dict[str, Any]) -> None:
        """把一条 ``to_wire`` 快照追加为一行 JSON。

        磁盘错误静默忽略(日志不拖垮采集);进程崩溃留下的半行由
        :func:`load_journal` 跳过。

        Args:
            wire: ``TaskRecord.to_wire()`` 的产出。

        Returns:
            None

        复杂度:
            时间 O(快照大小),空间 O(1)。
        """
        line = json.dumps(wire, ensure_ascii=False) + "\n"
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._path, "a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line)
        except OSError:
            return

    def rewrite(self, records: list[dict[str, Any]]) -> None:
        """把日志压缩成给定快照集合(先写临时文件再原子替换)。

        任务管理器清理终态任务后调用。写失败时保留旧文件:日志损坏不能影响
        任务本身,下次启动仍能读回旧历史。

        Args:
            records: 要保留的 ``to_wire`` 形状快照(按期望顺序)。

        Returns:
            None

        复杂度:
            时间 O(记录总大小),空间 O(记录总大小)。
        """
        payload = "".join(
            json.dumps(doc, ensure_ascii=False) + "\n" for doc in records
        )
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(self._path, payload, fsync=False)
        except OSError:
            return
