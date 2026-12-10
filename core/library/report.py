"""采集覆盖报告:未知段、未落地角色、导出失败与不可播键的落盘记录。

本模块收集剧情诊断并序列化覆盖报告;采集字段由采集流水线
(``collector.pipeline.collect``)聚合,报告路径由调用方决定(默认
``collector.paths.default_report_path(<game>)``,按游戏分目录,不进库)。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class StoryCoverage:
    """剧情扫描的工作区诊断，不属于 StoryProgram 或库内数据。

    Attributes:
        issues: 含 key/grid/line/reason 的诊断；附加字段保留问题原值。
        text_lengths: 每张 grid 的 expected/actual/matches 对账结果。
        not_playable: 章节资源键到原因集合；不能据指令数组非空判定可播。
    """

    issues: list[dict[str, Any]] = field(default_factory=list)
    text_lengths: list[dict[str, Any]] = field(default_factory=list)
    not_playable: dict[str, set[str]] = field(default_factory=dict)

    def record_issue(self, key: str, grid: str, line: int | None,
                     reason: str, blocking: bool = True, **details: Any) -> None:
        """记录诊断；blocking 为真时同时把对应章节标为不可播。

        Args:
            key: 章节资源键。
            grid: 原始 grid 名；章级问题为空串。
            line: 原表 rowIndex；章级问题为 None。
            reason: 稳定的机器可读原因码。
            blocking: 该问题是否阻断忠实回放。``row_padding`` 这类不含信息的
                形态问题为 ``False``：仍然写进 ``issues`` 供报告如实呈现，但
                不进 ``not_playable``，以免"不可播"这个信号被稀释。
            **details: 原始列名、命令、非空列或长度等 JSON 数据。

        Returns:
            None.

        Raises:
            无。

        复杂度:
            时间/空间 O(附加字段数)，不复制字段内的列表。
        """
        self.issues.append({"key": key, "grid": grid, "line": line, "reason": reason, **details})
        if blocking:
            self.not_playable.setdefault(key, set()).add(reason)


def write_coverage_report(
    path: str | Path,
    game: str,
    generation: str,
    unknown_sections: Iterable[str],
    unimplemented_roles: Iterable[str],
    export_failures: Iterable[str],
    skipped_keys: int,
    not_playable: Iterable[str],
    unresolved_closures: Iterable[str] = (),
    *,
    story_coverage: StoryCoverage | None = None,
    dedup: dict | None = None,
    source_mode: str | None = None,
) -> Path:
    """写出采集覆盖报告。

    Args:
        path: JSON 输出路径。
        game: 游戏 id。
        generation: 目标代际 id；失败且未分配代际时可为空串。
        unknown_sections: 未被游戏模块已知段集合覆盖的段名。
        unimplemented_roles: 未落地角色。
        export_failures: 导出失败逐条说明。
        skipped_keys: 索引阶段跳过的键数。
        not_playable: 原有 ``complete=false`` 的条目键，原样保留其含义。
        unresolved_closures: 未解析的 bundle 闭包问题。
        story_coverage: 剧情扫描接收器；其不可播键与原条目键取并集。
        dedup: 硬链接去重账目 ``{"linked": int, "fallback": [relpath]}``。
        source_mode: 可选采集来源标记；离线快照须显式记录为 ``offline_snapshot``。

    Returns:
        Path: 实际写入的报告路径。

    Raises:
        OSError: 创建目录或写文件失败。
        TypeError: 报告附加数据不是 JSON 可序列化数据。

    报告兼容性:
        保持 schema 1 和全部旧字段。仅传入 story_coverage 时增加
        story_issues、story_text_lengths、not_playable_reasons；仅传入 dedup 时
        增加 dedup 字段。旧读者把缺省字段视为空。not_playable 仍是
        不可播资源键列表，原因明细单列，不把原因字符串混入键列表。

    复杂度:
        时间 O(S + K log K)，空间 O(S)，S 为报告字段总长度，K 为去重字段项数。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    unavailable = set(not_playable)
    if story_coverage is not None:
        unavailable.update(story_coverage.not_playable)
    payload = {
        "schema": 1,
        "game": game,
        "generation": generation,
        "unknown_sections": sorted(set(unknown_sections)),
        "unimplemented_roles": sorted(set(unimplemented_roles)),
        "export_failures": list(export_failures),
        "skipped_keys": skipped_keys,
        "not_playable": sorted(unavailable),
        "unresolved_closures": sorted(set(unresolved_closures)),
    }
    if story_coverage is not None:
        payload.update({
            "story_issues": story_coverage.issues,
            "story_text_lengths": story_coverage.text_lengths,
            "not_playable_reasons": {
                key: sorted(reasons) for key, reasons in sorted(story_coverage.not_playable.items())
            },
        })
    if dedup is not None:
        payload["dedup"] = {
            "linked": int(dedup.get("linked", 0)),
            "fallback": sorted(dedup.get("fallback", [])),
        }
    if source_mode is not None:
        payload["source_mode"] = source_mode
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
