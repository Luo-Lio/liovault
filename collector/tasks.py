"""采集任务化:后台线程执行 runner,暴露五态快照与**协作式**取消。

设计要点:

- **runner 契约**:``runner(payload, on_progress, should_cancel) -> str``,返回新代际 id。
  ``on_progress`` 收 :class:`~collector.pipeline.ProgressEvent`;``should_cancel`` 是无参
  轮询谓词 —— 取消**只能**由 runner 自己轮询、收尾(抛
  :class:`~collector.pipeline.Cancelled`),管理器**不杀线程**。
- **五态**:``PENDING → RUNNING → {DONE, FAILED, CANCELLED}``;终态之后不再变化。
- **快照不可变**:``TaskRecord`` 是 frozen dataclass,每次变化换一个新快照,
  查询方拿到的是当时的只读视图,不会被后续推进改动。
- **fail-closed**:未知任务 id 一律 ``KeyError``(``get`` 与 ``cancel`` 都是);
  失败必须记 ``error``,绝不静默变成 ``DONE``。

``ProgressEvent`` 的定义在 :mod:`collector.pipeline`(生产者是 ``collect``);本模块
转发导入,使任务侧接口与计划一致,同时避免 pipeline ↔ tasks 的循环依赖。
"""

from __future__ import annotations

import builtins
import contextlib
import dataclasses
import enum
import hashlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from collector.pipeline import Cancelled, ProgressEvent
from collector.task_logs import TaskLogStore
from core.library.presentation import user_safe_text
from core.timeutil import utc_now as _utc_now

_LOGGER = logging.getLogger("dsv.collector.tasks")

__all__ = [
    "DuplicateTaskError",
    "ProgressEvent",
    "TaskBlocked",
    "TaskManager",
    "TaskRecord",
    "TaskState",
]

#: 终态任务默认保留时长(秒);超过后由任务管理器清理。缺省 7 天,
#: 与 :data:`host.settings.DEFAULT_TASK_RETENTION_DAYS` 保持同一口径。
DEFAULT_RETENTION_SECONDS = 7 * 24 * 3600.0

#: 默认不因条数额外保留已过期的终态任务。
DEFAULT_KEEP_PER_GAME = 0


def _canonical_payload(value: Any) -> Any:
    """递归归一化 payload:对象按键排序,列表按元素内容排序。

    列表里的元素不一定是字符串:基础资料更新会带 ``alternatives`` 这类
    字典列表,直接 ``sorted`` 会因字典不可比较而抛错。这里先归一化每个
    元素,再按稳定 JSON 文本排序,既保留「同范围不同顺序同指纹」,也接受
    任意可序列化的嵌套值。
    """
    if isinstance(value, dict):
        return {key: _canonical_payload(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        items = [_canonical_payload(item) for item in value]
        return sorted(
            items,
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True, default=str),
        )
    return value


def _payload_fingerprint(payload: dict) -> str:
    """把一次请求归一化成去重指纹(列表排序,键排序,稳定 JSON)。

    Args:
        payload: 已校验的任务 payload。

    Returns:
        str: 十六进制 SHA-256。同一游戏、同一范围的重复请求得到同一指纹。

    复杂度:
        时间/空间 O(payload 大小)。
    """
    canonical = _canonical_payload(payload)
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class DuplicateTaskError(RuntimeError):
    """同一资源范围已有活动任务;调用方应改用已有任务而不是新建。"""

    def __init__(self, existing_id: str, message: str) -> None:
        super().__init__(message)
        self.existing_id = str(existing_id)


class TaskBlocked(RuntimeError):
    """任务队列被临时冻结(库迁移/接管期间),新任务此时不能开始。"""


class TaskState(enum.Enum):
    """采集任务的生命周期状态(五态;线上形状见 :meth:`TaskRecord.to_wire`)。"""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: 仍在跑、不可重复创建同范围任务的状态。
ACTIVE_STATES = frozenset({TaskState.PENDING, TaskState.RUNNING})


@dataclass(frozen=True)
class TaskRecord:
    """一次采集任务的状态快照(**不可变**)。

    Attributes:
        id: 任务 id(``uuid4().hex``)。
        game: 目标游戏 id。
        scope: 请求范围(请求 payload 去掉 ``game`` 的其余键)。
        state: 五态之一。
        progress: 最近一次真实进度事件;首个事件之前为 ``None``。
        error: 失败原因(``FAILED`` 必有);成功与取消为 ``None``。
        generation: 成功时 runner 返回的新代际 id;未成功为 ``None``。
        started_at: 任务创建时间(UTC ISO8601)。
        ended_at: 终态时间;仍在进行为 ``None``。
        fingerprint: 请求范围指纹(同类资源重复提交时用于拒绝)。
    """

    id: str
    game: str
    scope: dict
    state: TaskState
    progress: ProgressEvent | None
    error: str | None
    generation: str | None
    started_at: str | None
    ended_at: str | None
    fingerprint: str = ""

    def to_wire(self) -> dict:
        """转成可 JSON 序列化的线上形状(状态用**小写字符串**)。

        Returns:
            dict: ``{id, game, scope, state, progress, error, generation,
            started_at, ended_at}``;``progress`` 为
            ``{phase, done, total, message, percent, bytesDone, bytesTotal}``
            或 ``None``(首个事件之前,不得伪造 0/0)。

        复杂度:
            时间/空间 O(scope 大小)。
        """
        progress = None
        if self.progress is not None:
            progress = {
                "phase": self.progress.phase,
                "done": self.progress.done,
                "total": self.progress.total,
                "message": user_safe_text(self.progress.message),
            }
            if self.progress.percent is not None:
                progress["percent"] = self.progress.percent
            if self.progress.bytes_done is not None:
                progress["bytesDone"] = self.progress.bytes_done
            if self.progress.bytes_total is not None:
                progress["bytesTotal"] = self.progress.bytes_total
        return {
            "id": self.id,
            "game": self.game,
            "scope": dict(self.scope),
            "state": self.state.value,
            "progress": progress,
            "error": user_safe_text(self.error) if self.error else None,
            # 保留字段兼容旧面板，但不把内部版本号发送到用户界面。
            "generation": None,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


class TaskManager:
    """把采集 runner 跑在后台线程里,并提供快照查询与协作式取消。

    **线程有界结束的保证**:

    1. ``start`` 只登记快照并拉起线程,立即返回(不阻塞调用方);
    2. 线程是守护线程 —— 即使 runner 违约不返回,也不会把进程退出拖住;
    3. 取消是协作式的:``cancel`` 只置 ``threading.Event``,由 runner 轮询
       ``should_cancel`` 后自己收尾(抛 :class:`Cancelled`);
    4. 管理器**不** ``join``、**不** ``kill`` 线程(线程无法被杀,假装能杀只会
       留下半截代际),「有界结束」由 runner 契约负责,测试用 ``Event`` 屏障收口。

    Args:
        runner: ``runner(payload, on_progress, should_cancel) -> str``;见模块 docstring。
        on_record: 可选的快照落盘回调(``TaskRecord`` 每次变化都会调用;
            传 ``TaskJournal.append`` 类对象即得任务日志,失败由回调自己吞)。
        log_store: 可选的内存任务时间线存储。
        on_prune: 可选清理回调 ``(removed, remaining) -> None``;任务被清理后调用,
            用于压缩落盘日志(失败由回调自己吞)。
        finished_retention: 终态任务保留秒数;``None`` 用默认 7 天。
        keep_per_game: 过期后仍额外保留的每游戏最近终态任务条数;默认 0。
    """

    def __init__(
        self,
        runner: Callable[..., str],
        on_record: Callable[[Any], None] | None = None,
        log_store: TaskLogStore | None = None,
        *,
        on_prune: Callable[[list[TaskRecord], list[TaskRecord]], None] | None = None,
        finished_retention: float | None = DEFAULT_RETENTION_SECONDS,
        keep_per_game: int = DEFAULT_KEEP_PER_GAME,
    ) -> None:
        """构造任务管理器。

        Args:
            runner: 见类 docstring 的 runner 契约。
            on_record: 见类 docstring(任务落盘)。
            log_store: 可选的内存任务时间线存储。
            on_prune: 见类 docstring。
            finished_retention: 见类 docstring。
            keep_per_game: 见类 docstring;默认配置严格按保留期清理。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        self._runner = runner
        self._on_record = on_record
        self._log_store = log_store
        self._on_prune = on_prune
        self._finished_retention = (
            DEFAULT_RETENTION_SECONDS if finished_retention is None
            else max(0.0, float(finished_retention))
        )
        self._keep_per_game = max(0, int(keep_per_game))
        # 快照与取消事件共用一把锁:读状态与改状态之间不会被撕裂。
        self._lock = threading.Lock()
        # 同一游戏的任务按创建顺序串行执行:第二个任务先停在 PENDING,
        # 前一个进入终态后再拿到执行权。不同游戏不受影响,仍可并行。
        self._turn = threading.Condition(self._lock)
        self._game_active: dict[str, str] = {}
        self._game_queues: dict[str, list[str]] = {}
        self._records: dict[str, TaskRecord] = {}
        self._cancellations: dict[str, threading.Event] = {}
        # 后台自动任务(启动时的基础资料更新等)标记;用户任务提交时让位。
        self._background: dict[str, bool] = {}
        # 迁移/接管期间冻结新任务;None 表示正常接受。
        self._blocked_reason: str | None = None

    @property
    def retention_seconds(self) -> float:
        """返回当前终态任务保留秒数(线程安全的只读快照)。

        Returns:
            float: 保留秒数(非负)。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            return self._finished_retention

    @property
    def blocked_reason(self) -> str | None:
        """返回任务队列的冻结原因(``None`` = 正常接受新任务)。

        Returns:
            str | None: 冻结原因;未冻结为 ``None``。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            return self._blocked_reason

    def set_blocked(self, reason: str | None) -> None:
        """冻结或解冻新任务(库迁移/接管期间使用;线程安全)。

        冻结只影响**新建**任务,已在跑的任务不受影响;调用方应保证冻结前
        没有活动任务,否则迁移复制的是移动中的库。传 ``None`` 解冻。

        Args:
            reason: 冻结原因(非空字符串);``None`` 表示解冻。

        Returns:
            None

        Raises:
            ValueError: 原因不是非空字符串(解冻用 ``None`` 除外)。

        复杂度:
            时间/空间 O(1)。
        """
        if reason is not None:
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("冻结原因必须是非空字符串")
            reason = reason.strip()
        with self._lock:
            self._blocked_reason = reason

    def has_active_tasks(self) -> bool:
        """判断是否有 ``pending`` / ``running`` 任务(线程安全的只读快照)。

        Returns:
            bool: 存在活动任务时为 ``True``。

        复杂度:
            时间 O(任务数),空间 O(1)。
        """
        with self._lock:
            return any(
                record.state in ACTIVE_STATES for record in self._records.values()
            )

    def _raise_if_blocked_locked(self) -> None:
        """在已持有锁时拒绝新任务(调用方保证 ``_lock`` 已获取)。

        Raises:
            TaskBlocked: 队列处于冻结状态。

        复杂度:
            时间/空间 O(1)。
        """
        if self._blocked_reason is not None:
            raise TaskBlocked(self._blocked_reason)

    def set_retention(self, seconds: float) -> None:
        """运行时修改终态任务保留期(线程安全;负值按 0 处理)。

        设置页改 ``taskRetentionDays`` 后由 launcher 立即调用,不必重启进程。
        已经在跑的任务不受影响,下一次 :meth:`prune_finished` 起按新值判定。

        Args:
            seconds: 保留秒数。

        Returns:
            None

        Raises:
            TypeError: 取值无法转成浮点数。

        复杂度:
            时间/空间 O(1)。
        """
        try:
            value = float(seconds)
        except (TypeError, ValueError) as exc:
            raise TypeError(f"retention_seconds 必须是数字,收到 {seconds!r}") from exc
        with self._lock:
            self._finished_retention = max(0.0, value)

    def start(self, payload: dict, *, background: bool = False) -> str:
        """登记一个新任务并在后台线程启动 runner,立即返回任务 id。

        Args:
            payload: 任务参数(``game`` 记入 ``TaskRecord.game``,其余键记入
                ``TaskRecord.scope``)。
            background: 是否为后台自动任务(例如启动时的基础资料更新)。
                后台任务在同游戏有用户任务提交时会被请求取消,把队列让给
                用户;用户任务本身不受影响。

        Returns:
            str: 新任务 id(``uuid4().hex``)。

        Raises:
            TypeError: ``payload`` 不是 ``dict``(fail-closed,不静默当空任务)。
            TaskBlocked: 任务队列处于冻结状态(库迁移/接管期间)。
            DuplicateTaskError: 同游戏、同范围的资源已有活动任务在跑。

        复杂度:
            时间/空间 O(payload 大小 + 活动任务数)。
        """
        if not isinstance(payload, dict):
            raise TypeError(f"payload 必须是 dict,收到 {type(payload).__name__}")
        with self._lock:
            self._raise_if_blocked_locked()
        # 先清掉过期终态,避免历史把去重判断和接口体积拖大。
        self.prune_finished()
        task_id = uuid.uuid4().hex
        fingerprint = _payload_fingerprint(payload)
        game = str(payload.get("game", ""))
        record = TaskRecord(
            id=task_id,
            game=game,
            # game 已有独立字段;其余键就是本次请求的范围(向导 payload 是平铺的)。
            scope={key: value for key, value in payload.items() if key != "game"},
            state=TaskState.PENDING,
            progress=None,
            error=None,
            generation=None,
            started_at=_utc_now(),
            ended_at=None,
            fingerprint=fingerprint,
        )
        cancellation = threading.Event()
        preempted: list[str] = []
        with self._lock:
            # 冻结与登记共用一把锁:冻结返回后不会再有新任务溜进来。
            self._raise_if_blocked_locked()
            for existing in self._records.values():
                if (
                    existing.state in ACTIVE_STATES
                    and existing.game == game
                    and existing.fingerprint == fingerprint
                ):
                    raise DuplicateTaskError(
                        existing.id,
                        "这组资源已经在下载任务里了,不用重复创建",
                    )
            self._records[task_id] = record
            self._cancellations[task_id] = cancellation
            self._background[task_id] = bool(background)
            self._game_queues.setdefault(game, []).append(task_id)
            # 用户任务优先:同游戏的后台自动任务让位,不再让一次长时间
            # 基础资料更新把导入、手动更新一直压在 pending。
            if not background:
                for other_id, is_background in self._background.items():
                    if not is_background or other_id == task_id:
                        continue
                    other = self._records.get(other_id)
                    if (
                        other is None
                        or other.game != game
                        or other.state not in ACTIVE_STATES
                    ):
                        continue
                    self._cancellations[other_id].set()
                    preempted.append(other_id)
            self._turn.notify_all()
        for other_id in preempted:
            self._append_task_log(other_id, "后台任务让位给用户任务,已请求取消")
        thread = threading.Thread(
            target=self._run,
            args=(task_id, payload, cancellation),
            name=f"collect-{task_id[:8]}",
            # 守护线程:runner 违约时也不拖住进程退出(管理器不会去杀它)。
            daemon=True,
        )
        thread.start()
        return task_id

    def get(self, task_id: str) -> TaskRecord:
        """读取任务快照。

        Args:
            task_id: 任务 id。

        Returns:
            TaskRecord: 调用时刻的不可变快照。

        Raises:
            KeyError: 未知任务 id(fail-closed,不返回伪造的空任务)。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            record = self._records.get(task_id)
        if record is None:
            raise KeyError(f"未知任务: {task_id}")
        return record

    def cancel(self, task_id: str) -> bool:
        """请求取消任务(协作式:置取消事件,由 runner 自己收尾)。

        Args:
            task_id: 任务 id。

        Returns:
            bool: 任务仍在 ``PENDING`` / ``RUNNING``(请求已受理)为 ``True``;
            已到终态、无可取消为 ``False``。

        Raises:
            KeyError: 未知任务 id(fail-closed,不谎报 ``False``)。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            record = self._records.get(task_id)
            if record is None:
                raise KeyError(f"未知任务: {task_id}")
            if record.state not in (TaskState.PENDING, TaskState.RUNNING):
                return False
            self._cancellations[task_id].set()
            # 排队中的线程在条件变量上等待;取消后立即唤醒它收尾。
            self._turn.notify_all()
        return True

    def list(self) -> list[TaskRecord]:
        """按**启动顺序**返回全部任务快照(界面任务列表就是这个顺序)。

        返回前顺手清理过期终态任务;没有可清理项时不写盘、不回调。

        Returns:
            list[TaskRecord]: 快照列表;没有任务时返回空列表。

        复杂度:
            时间/空间 O(任务数)。
        """
        self.prune_finished()
        with self._lock:
            return list(self._records.values())

    def prune_finished(
        self,
        *,
        retention_seconds: float | None = None,
        keep_per_game: int | None = None,
    ) -> builtins.list[TaskRecord]:
        """清理过期终态任务(成功、失败、取消一视同仁)。

        终态任务超过保留时长后清理。可选的 ``keep_per_game`` 仅在显式设为
        正数时,额外保留每个游戏最近的若干条过期记录;不会按条数提前清理新记录。
        仍在 ``PENDING`` / ``RUNNING`` 的任务永不清理。

        Args:
            retention_seconds: 覆盖默认保留秒数;``None`` 用构造参数。
            keep_per_game: 覆盖过期后额外保留的每游戏条数;``None`` 用构造参数,
                默认 0。

        Returns:
            list[TaskRecord]: 已清理的任务快照(按原顺序)。没有清理时为空列表。

        复杂度:
            时间 O(任务数 + 每游戏排序),空间 O(过期保留与被清理任务数)。
        """
        if retention_seconds is None:
            # 运行时改期与清理共用同一把锁读,不会读到写了一半的值。
            with self._lock:
                retention = self._finished_retention
        else:
            retention = max(0.0, float(retention_seconds))
        keep = self._keep_per_game if keep_per_game is None else max(0, int(keep_per_game))
        now = time.time()
        removed: list[TaskRecord] = []
        remaining: list[TaskRecord] = []
        with self._lock:
            terminal_by_game: dict[str, list[TaskRecord]] = {}
            for record in self._records.values():
                if record.state in ACTIVE_STATES:
                    continue
                terminal_by_game.setdefault(record.game, []).append(record)
            keep_ids: set[str] = set()
            if keep > 0:
                for group in terminal_by_game.values():
                    ordered = sorted(
                        group,
                        key=lambda item: item.ended_at or item.started_at or "",
                        reverse=True,
                    )
                    keep_ids.update(item.id for item in ordered[:keep])
            for task_id, record in list(self._records.items()):
                if record.state in ACTIVE_STATES:
                    remaining.append(record)
                    continue
                stale = False
                ended = record.ended_at or record.started_at
                if not ended:
                    stale = True
                else:
                    try:
                        stamp = datetime.strptime(
                            ended, "%Y-%m-%dT%H:%M:%SZ"
                        ).replace(tzinfo=timezone.utc).timestamp()
                        stale = now - stamp > retention
                    except ValueError:
                        stale = True
                if stale and task_id not in keep_ids:
                    removed.append(record)
                    self._records.pop(task_id, None)
                    self._cancellations.pop(task_id, None)
                else:
                    remaining.append(record)
        if removed and self._on_prune is not None:
            with contextlib.suppress(Exception):
                self._on_prune(removed, remaining)
        return removed

    def task_log(self, task_id: str) -> builtins.list[str]:
        """返回任务的内存时间线；未装配存储或任务未知时返回空列表。

        Args:
            task_id: 任务 id。

        Returns:
            list[str]: 时间线行副本。

        复杂度:
            时间/空间 O(任务保留行数)。
        """
        if self._log_store is None:
            return []
        return self._log_store.lines(task_id)

    def _await_turn(
        self, task_id: str, game: str, cancellation: threading.Event
    ) -> bool:
        """等待本游戏的执行权;前一个任务终态后才轮到本任务。

        Args:
            task_id: 任务 id。
            game: 目标游戏 id。
            cancellation: 本次任务的取消事件。

        Returns:
            bool: 拿到执行权为 ``True``;排队期间被取消为 ``False``。

        复杂度:
            等待期间每 0.2 秒检查一次取消;空间 O(1)。
        """
        with self._turn:
            queue = self._game_queues.setdefault(game, [])
            while True:
                if cancellation.is_set():
                    with contextlib.suppress(ValueError):
                        queue.remove(task_id)
                    self._turn.notify_all()
                    return False
                if self._game_active.get(game) is None and queue and queue[0] == task_id:
                    queue.pop(0)
                    self._game_active[game] = task_id
                    return True
                self._turn.wait(timeout=0.2)

    def _release_turn(self, task_id: str, game: str) -> None:
        """释放本游戏的执行权,唤醒下一个排队任务。

        Args:
            task_id: 刚结束的任务 id。
            game: 目标游戏 id。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        with self._turn:
            if self._game_active.get(game) == task_id:
                self._game_active.pop(game, None)
            self._turn.notify_all()

    def _run(self, task_id: str, payload: dict, cancellation: threading.Event) -> None:
        """后台线程主体:排队拿到执行权后跑 runner,并把结果落成终态快照。

        同一游戏只允许一个 runner 在跑;排队中的任务保持 ``PENDING``,取消后
        直接从队列移除。本方法**绝不**让异常逃出线程:任何异常都转成
        ``FAILED`` 并记 ``error``,避免任务永远停在 ``RUNNING``(fail-closed)。

        Args:
            task_id: 任务 id。
            payload: 任务参数(原样传给 runner)。
            cancellation: 本次任务的取消事件(以 ``is_set`` 作为 ``should_cancel``)。

        Returns:
            None

        复杂度:
            时间由 runner 决定;空间 O(1)。
        """
        game = str(payload.get("game", ""))
        if not self._await_turn(task_id, game, cancellation):
            self._append_task_log(task_id, "任务取消（排队中）")
            self._replace(task_id, state=TaskState.CANCELLED, ended_at=_utc_now())
            return
        try:
            if self._log_store is not None:
                with contextlib.suppress(Exception):
                    self._log_store.begin(task_id)
                self._append_task_log(task_id, f"任务开始 · {game}")
            # 拿到执行权后、真正开跑前再看一次取消:排队期间用户可能已经撤销。
            if cancellation.is_set():
                self._append_task_log(task_id, "任务取消（启动前）")
                self._replace(task_id, state=TaskState.CANCELLED, ended_at=_utc_now())
                return
            self._replace(task_id, state=TaskState.RUNNING)
            try:
                generation = self._runner(
                    payload,
                    lambda event: self._record_progress(task_id, event),
                    cancellation.is_set,
                )
            except Cancelled:
                # 取消是正常收尾、不是失败:只记状态,不写 error(界面据状态区分)。
                self._append_task_log(task_id, "任务取消")
                self._replace(task_id, state=TaskState.CANCELLED, ended_at=_utc_now())
            except BaseException as exc:
                # 连 KeyboardInterrupt/SystemExit 在内一并落成 FAILED:线程里静默死掉
                # 会让任务永远停在 RUNNING,比"记错一个名字"严重得多。
                error = user_safe_text(f"{type(exc).__name__}: {exc}")
                self._append_task_log(task_id, f"任务失败: {error}")
                _LOGGER.error(
                    "任务失败 id=%s game=%s error=%s",
                    task_id,
                    game,
                    " ".join(error.split())[:500],
                )
                self._replace(
                    task_id,
                    state=TaskState.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                    ended_at=_utc_now(),
                )
            else:
                # runner 在取消事件置位后仍跑完并返回:以**真实结果**为准记 DONE
                # (代际确实已发布,谎报 cancelled 才是错的)。
                self._append_task_log(task_id, "任务完成")
                self._mark_progress_complete(task_id)
                self._replace(
                    task_id,
                    state=TaskState.DONE,
                    generation=str(generation) if generation is not None else None,
                    ended_at=_utc_now(),
                )
        finally:
            if self._log_store is not None:
                with contextlib.suppress(Exception):
                    self._log_store.end()
            self._release_turn(task_id, game)

    def _mark_progress_complete(self, task_id: str) -> None:
        """把成功任务的总进度补到 100%,避免停在最后一个阶段的上界。

        阶段权重把 ``publish`` 收在 99、``prune`` 收在 100;任务成功但没有实际
        清理动作时最后一条事件是 99。终态完成即 100,不靠界面猜。
        """
        with self._lock:
            current = self._records.get(task_id)
            event = current.progress if current is not None else None
        if event is None or event.percent is None or event.percent >= 100.0:
            return
        self._replace(task_id, progress=dataclasses.replace(event, percent=100.0))

    def _record_progress(self, task_id: str, event: ProgressEvent) -> None:
        """记录 runner 上报的一次进度事件(换新快照)。

        Args:
            task_id: 任务 id。
            event: 进度事件。

        Returns:
            None

        复杂度:
            时间/空间 O(1)。
        """
        message = user_safe_text(event.message)
        with self._lock:
            current = self._records.get(task_id)
            previous = current.progress if current is not None else None
        # 总进度只增不减:清单刷新、阶段切换都不会让进度条从 90% 跳回 5%。
        if (
            event.percent is not None
            and previous is not None
            and previous.percent is not None
            and event.percent < previous.percent
        ):
            event = dataclasses.replace(event, percent=previous.percent)
        line = f"[{event.phase}] {event.done}/{event.total}"
        if event.percent is not None:
            line += f" {event.percent:g}%"
        if message:
            line += f" {message}"
        self._append_task_log(task_id, line)
        self._replace(task_id, progress=event)

    def _append_task_log(self, task_id: str, line: str) -> None:
        """尽力追加时间线行，不让辅助日志影响任务状态机。

        Args:
            task_id: 任务 id。
            line: 时间线内容。

        Returns:
            None

        复杂度:
            时间/空间 O(文本长度)。
        """
        if self._log_store is None:
            return
        with contextlib.suppress(Exception):
            self._log_store.append(task_id, line)

    def _replace(self, task_id: str, **changes: Any) -> None:
        """用 :func:`dataclasses.replace` 换一个新快照(不原地改 frozen 记录)。

        换出后若装配了 ``on_record``,把新快照交给它(任务落盘);
        回调抛出的异常吞掉 —— 落盘失败不能拖垮任务状态机。

        Args:
            task_id: 任务 id。
            **changes: 要替换的字段。

        Returns:
            None

        Raises:
            KeyError: 未知任务 id(仅内部调用,正常不会发生)。

        复杂度:
            时间/空间 O(1)。
        """
        with self._lock:
            record = dataclasses.replace(self._records[task_id], **changes)
            self._records[task_id] = record
            if record.state not in ACTIVE_STATES:
                self._background.pop(task_id, None)
        if self._on_record is not None:
            with contextlib.suppress(Exception):
                self._on_record(record.to_wire())
