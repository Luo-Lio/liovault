"""取消与进度用例:取消不得留半截代际、不得破坏旧代际、进度必须单调且非零。

用例覆盖取消与进度契约。``offline_deps`` 指向的清单只含
``KNOWN_GROUP`` 一个组,故范围一律写 ``Scope(groups=[KNOWN_GROUP], limit=1)``。
"""

import pytest

from collector.pipeline import Cancelled, Scope, collect
from core.library.manifest import read_manifest
from core.library.verify import verify_generation
from core.library.writer import list_orphan_generations
from tests.conftest import KNOWN_GROUP
from tests.helpers import list_staging


def test_cancel_before_publish_leaves_nothing(tmp_library, offline_deps):
    """发布前取消:暂存区为空、没有指针、没有孤立代际。"""
    seen = []
    with pytest.raises(Cancelled):
        collect(tmp_library, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
                "https://example.invalid/", **offline_deps, on_progress=seen.append,
                should_cancel=lambda: len(seen) >= 2)
    assert list_staging(tmp_library) == []
    assert read_manifest(tmp_library) is None
    assert not list_orphan_generations(tmp_library, "tskx")


def test_cancel_keeps_previous_generation_active(tmp_library_with_g0001, offline_deps):
    """取消不得动旧代际:指针仍指向 g0001,且该代际仍能通过校验。"""
    with pytest.raises(Cancelled):
        collect(tmp_library_with_g0001, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
                "https://example.invalid/", **offline_deps, should_cancel=lambda: True)
    assert read_manifest(tmp_library_with_g0001).games[0].generation == "g0001"
    assert verify_generation(tmp_library_with_g0001, "tskx", "g0001").ok


def test_progress_monotonic_within_phase(tmp_library, offline_deps):
    """同一阶段内 ``done`` 只能单调不减(进度不许回退)。"""
    events = []
    collect(tmp_library, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
            "https://example.invalid/", **offline_deps, on_progress=events.append)
    for phase in {e.phase for e in events}:
        assert [e.done for e in events if e.phase == phase] == sorted(
            e.done for e in events if e.phase == phase
        )


@pytest.mark.parametrize("after_events", [1, 2, 3, 4])
def test_cancel_at_each_checkpoint_leaves_nothing(tmp_library, offline_deps, after_events):
    """四个检查点(下载前 / 导出前 / 合并前 / 发布前)任一命中都不得留下落盘痕迹。

    参数是「已收到的进度事件数」:它在四个检查点各命中一次 —— 若实现漏掉某个
    检查点,对应用例会因为跑完整个流程而**不抛 Cancelled** 或留下代际而失败。
    """
    seen = []
    with pytest.raises(Cancelled):
        collect(tmp_library, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
                "https://example.invalid/", **offline_deps, on_progress=seen.append,
                should_cancel=lambda: len(seen) >= after_events)
    assert list_staging(tmp_library) == []
    assert read_manifest(tmp_library) is None
    assert not (tmp_library / "generations").exists()
    # 取消后不得再报「发布」——否则就是假进度。
    assert "publish" not in {event.phase for event in seen}


def test_cancel_with_existing_generation_keeps_bytes_intact(tmp_library_with_g0001, offline_deps):
    """字节级断言:取消后旧代际文件内容不变、暂存区为空、没有孤立代际。"""
    def snapshot(root):
        """列出代际目录下全部文件的内容(相对路径 → 字节)。"""
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in (root / "generations").rglob("*")
            if path.is_file()
        }

    before = snapshot(tmp_library_with_g0001)
    with pytest.raises(Cancelled):
        collect(tmp_library_with_g0001, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
                "https://example.invalid/", **offline_deps, should_cancel=lambda: True)
    assert snapshot(tmp_library_with_g0001) == before
    assert list_staging(tmp_library_with_g0001) == []
    assert list_orphan_generations(tmp_library_with_g0001, "tskx") == []
    assert read_manifest(tmp_library_with_g0001).games[0].generation == "g0001"


def test_progress_reports_all_five_phases_with_positive_totals(tmp_library, offline_deps):
    """五个阶段都要有真实事件;``total`` 必须是正整数(不得出现 0 当分母的假值)。"""
    events = []
    collect(tmp_library, "tskx", Scope(groups=[KNOWN_GROUP], limit=1),
            "https://example.invalid/", **offline_deps, on_progress=events.append)
    assert [event.phase for event in events] == ["select", "download", "export", "merge", "publish"]
    assert all(event.total > 0 and 0 < event.done <= event.total for event in events)
    for phase in ("download", "export", "merge", "publish"):
        phase_events = [event for event in events if event.phase == phase]
        # 阶段收尾时 done 必须等于 total(否则进度条永远走不满)。
        assert phase_events[-1].done == phase_events[-1].total
