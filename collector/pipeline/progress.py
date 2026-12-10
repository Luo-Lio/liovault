"""采集阶段进度计算、通知与取消检查。"""

from dataclasses import dataclass

from collector.pipeline.errors import Cancelled

_PHASE_BANDS: dict[str, tuple[float, float]] = {
    "select": (0.0, 3.0),
    "download": (3.0, 65.0),
    "export": (65.0, 88.0),
    "merge": (88.0, 95.0),
    "publish": (95.0, 99.0),
    "prune": (99.0, 100.0),
}


def _overall_percent(phase: str, done: int, total: int) -> float | None:
    """把阶段内完成量折算成整条任务的百分比（未知阶段返回 ``None``）。

    Args:
        phase: 阶段名。
        done: 该阶段已完成项数。
        total: 该阶段总项数（必须为正）。

    Returns:
        float | None: ``0..100`` 的百分比；阶段不在权重表里时为 ``None``，由界面
        退回按阶段内 ``done/total`` 显示。

    复杂度:
        时间/空间 O(1)。
    """
    band = _PHASE_BANDS.get(phase)
    if band is None or total <= 0:
        return None
    ratio = max(0.0, min(1.0, done / total))
    start, end = band
    return round(start + (end - start) * ratio, 1)


@dataclass(frozen=True)
class ProgressEvent:
    """一次**真实**阶段推进的进度快照（供向导服务与观看层消费）。

    Attributes:
        phase: 阶段名，取 ``select`` / ``download`` / ``export`` / ``merge`` /
            ``publish`` / ``prune``。
        done: 该阶段已完成的工作项数（同阶段内单调不减）。
        total: 该阶段的**总工作项数**，在阶段开始时确定；恒为正，没有工作项的
            阶段**不发事件**（不做 0 分母的假进度）。
        message: 给界面看的一句话说明（如当前包名）；可为空。
        percent: 折算到整条任务的百分比；未知阶段为 ``None``。任务侧保证同一
            任务内单调不减，阶段切换不会让进度条倒退。
        bytes_done: 下载阶段已完成的真实字节数；其它阶段或未知时为 ``None``。
        bytes_total: 下载阶段的清单总字节数；清单里有包未给出正尺寸时为
            ``None``（不猜总量）。
    """

    phase: str
    done: int
    total: int
    message: str = ""
    percent: float | None = None
    bytes_done: int | None = None
    bytes_total: int | None = None


def _notify(
    on_progress,
    phase: str,
    done: int,
    total: int,
    message: str = "",
    *,
    bytes_done: int | None = None,
    bytes_total: int | None = None,
) -> None:
    """在真实阶段推进时回调一次进度（没有工作项或没有回调时为无操作）。

    Args:
        on_progress: 调用方回调（接收 :class:`ProgressEvent`）；``None`` 表示不回调。
        phase: 阶段名。
        done: 该阶段已完成项数。
        total: 该阶段总项数，由调用方在阶段开始时确定并原样传入。
        message: 一句话说明。
        bytes_done: 下载阶段已完成的字节数；其它阶段省略。
        bytes_total: 下载阶段的清单总字节数；未知时省略。

    Returns:
        None

    复杂度:
        时间/空间 O(1)。
    """
    # total <= 0 的阶段（例如空范围采集）没有真实进度可报，宁可不发事件，
    # 也不要把 0 当分母的假进度送进界面。
    if on_progress is None or total <= 0:
        return
    on_progress(ProgressEvent(
        phase, done, total, message,
        percent=_overall_percent(phase, done, total),
        bytes_done=bytes_done,
        bytes_total=bytes_total,
    ))


def _raise_if_cancelled(should_cancel) -> None:
    """协作式取消检查点：调用方请求取消即抛 :class:`Cancelled`。

    流水线**只**在检查点抛错，绝不"杀线程"；抛出的异常由 ``collect`` 的统一
    收尾路径接手（``writer.abort()`` 清暂存），因此命中取消不会留下半截代际。

    Args:
        should_cancel: 无参谓词；``None`` 表示不检查（默认不取消）。

    Returns:
        None

    Raises:
        Cancelled: ``should_cancel()`` 返回真。

    复杂度:
        时间/空间 O(1)。
    """
    if should_cancel is not None and should_cancel():
        raise Cancelled("采集已取消")
