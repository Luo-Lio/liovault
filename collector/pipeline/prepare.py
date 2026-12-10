"""采集准备：源身份漂移检查与旧代际合并决策。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from collector.pipeline.errors import AssetVersionDriftError, CorruptGenerationError
from collector.pipeline.generation import _load_generation_index
from collector.pipeline.scope import Scope, _is_full_scope
from core.library.presentation import summarize_failures
from core.library.schema import GenerationIndex, ManifestGame, SourceRef


@dataclass(frozen=True)
class GenerationPlan:
    """一次采集对旧代际的取舍结果。"""

    old: GenerationIndex | None
    full_rebuild: bool
    source_changed: bool


def plan_generation(
    root: Path,
    game_id: str,
    scope: Scope,
    source: SourceRef,
    active: ManifestGame | None,
    *,
    strict_identity: bool,
    require_full_initial: bool,
    rebuild_on_source_change: bool,
    allow_version_change: bool,
    verify: Callable[..., Any],
) -> GenerationPlan:
    """按源身份与模块能力决定是否沿用旧代际、是否整代重建。

    Args:
        root: 库根目录。
        game_id: 游戏 id。
        scope: 本次采集范围。
        source: 下载清单声明的源身份。
        active: 当前活动代际摘要；空库为 ``None``。
        strict_identity: 模块是否要求完整源身份校验。
        require_full_initial: 首次采集是否必须全范围。
        rebuild_on_source_change: 源身份变化时是否强制整代重建。
        allow_version_change: 是否允许跨资源版本切换。
        verify: 代际校验函数；由调用方注入，保留测试替换点。

    Returns:
        GenerationPlan: 旧索引、是否整代重建与源身份是否变化。

    Raises:
        AssetVersionDriftError: 版本或源身份漂移且未显式允许。
        CorruptGenerationError: 旧代际读取或校验失败。
        ValueError: 源身份变化或首次采集未使用全范围。
    """
    old: GenerationIndex | None = None
    source_changed = False
    if active is not None:
        if strict_identity:
            try:
                active_index = _load_generation_index(root, game_id, active.generation)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise CorruptGenerationError(
                    f"读取当前 generation 源身份失败:{active.generation}: {exc}"
                ) from exc
            source_changed = (
                active_index.source.asset_version != source.asset_version
                or active_index.source.catalog_hash != source.catalog_hash
            )
            if source_changed and not allow_version_change:
                raise AssetVersionDriftError(
                    "资源源身份漂移:当前 "
                    f"asset_version={active_index.source.asset_version!r}, "
                    f"catalog_hash={active_index.source.catalog_hash!r};下载清单 "
                    f"asset_version={source.asset_version!r}, catalog_hash={source.catalog_hash!r};"
                    "如确认整代重建请显式 allow_version_change=True。"
                )
            if source_changed and rebuild_on_source_change:
                if not _is_full_scope(scope):
                    raise ValueError(
                        "源身份变化后必须使用全范围采集:不限制 group/section/kind/prefix, "
                        "limit=0, quality='all', layer='all'。"
                    )
                # 新源身份必须从当前 catalog 全量重建,不把旧代际条目带入新代际。
                old = None
            else:
                verification = verify(
                    root, game_id, active.generation, index=active_index
                )
                if not verification.ok:
                    raise CorruptGenerationError(
                        "合并前旧代际校验失败:"
                        f"{active.generation}: {summarize_failures(verification.failures)}"
                    )
                old = active_index
        else:
            current_source = active.source_asset_version
            if current_source != source.asset_version and not allow_version_change:
                raise AssetVersionDriftError(
                    f"资源版本漂移:当前 {current_source!r},清单 {source.asset_version!r};"
                    "如确认整代切换请显式 allow_version_change=True。"
                )
            # TSKX 等既有模块保持原有语义:显式确认版本变化后仍允许增量合并。
            try:
                active_index = _load_generation_index(root, game_id, active.generation)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise CorruptGenerationError(
                    f"读取当前 generation 失败:{active.generation}: {exc}"
                ) from exc
            verification = verify(
                root, game_id, active.generation, index=active_index
            )
            if not verification.ok:
                raise CorruptGenerationError(
                    "合并前旧代际校验失败:"
                    f"{active.generation}: {summarize_failures(verification.failures)}"
                )
            old = active_index
    elif strict_identity and require_full_initial and not _is_full_scope(scope):
        raise ValueError(
            "首次采集必须使用全范围:不限制 group/section/kind/prefix, "
            "limit=0, quality='all', layer='all'。"
        )
    full_rebuild = bool(
        strict_identity
        and (
            (active is None and require_full_initial)
            or (source_changed and rebuild_on_source_change)
        )
    )
    return GenerationPlan(old=old, full_rebuild=full_rebuild, source_changed=source_changed)
