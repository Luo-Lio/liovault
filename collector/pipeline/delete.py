"""按插件选择器移除索引内容并事务化发布新代际。"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from collector.pipeline.derived import _stage_derived, _validate_derived_payloads
from collector.pipeline.errors import Cancelled
from collector.pipeline.model import _notify
from collector.pipeline.modules import _supports_keyword
from collector.pipeline.overlay import _view_overlay_path
from core.library import manifest
from core.library.layout import active_game_root, active_index_path
from core.library.locks import game_collection_lock
from core.library.manifest import read_manifest
from core.library.presentation import summarize_failures
from core.library.prune import apply_gc, plan_gc
from core.library.schema import SCHEMA, GenerationIndex
from core.library.verify import check_index_dependencies, verify_generation
from core.library.writer import GenerationWriter
from core.module import optional_capability


def _check_cancelled(should_cancel: Any | None) -> None:
    if should_cancel is not None and should_cancel():
        raise Cancelled("用户取消资源删除")


def _read_json_file(path: Path, label: str) -> dict[str, Any] | None:
    if path.is_symlink():
        raise ValueError(f"{label}不能是符号链接: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"{label}不是普通文件: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        raise ValueError(f"{label}无法读取: {path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是 JSON 对象: {path}")
    return value


def _managed_derived_files(game_root: Path) -> set[str]:
    """收集模块拥有的活树派生文档，拒绝链接与特殊文件。"""
    files: set[str] = set()
    for relative_root in ("derived", "view"):
        root = game_root / relative_root
        if root.is_symlink():
            raise ValueError(f"派生目录不能是符号链接: {root}")
        if not root.exists():
            continue
        if not root.is_dir():
            raise ValueError(f"派生路径不是目录: {root}")
        stack = [root]
        while stack:
            current = stack.pop()
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        raise ValueError(f"派生目录包含符号链接: {entry.path}")
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        path = Path(entry.path)
                        relpath = path.relative_to(game_root).as_posix()
                        if relpath != "derived/view/overlay.json":
                            files.add(relpath)
                    else:
                        raise ValueError(f"派生目录包含非普通文件: {entry.path}")
    return files


def _validate_selection_plan(
    value: Any, index: GenerationIndex, overlay: dict[str, Any] | None
) -> dict[str, list[str]]:
    if not isinstance(value, Mapping):
        raise ValueError("插件 plan_delete 必须返回对象")
    fields = ("keys", "story_keys", "character_ids", "art_ids")
    plan: dict[str, list[str]] = {}
    for field in fields:
        rows = value.get(field, [])
        if (
            not isinstance(rows, (list, tuple, set, frozenset))
            or any(not isinstance(row, str) or not row for row in rows)
        ):
            raise ValueError(f"插件删除计划字段 {field} 必须是字符串集合")
        plan[field] = sorted(set(rows))
    known_keys = {entry.key for entry in index.entries}
    if overlay is not None:
        known_keys.update(
            row["key"] for row in overlay.get("entries", [])
            if isinstance(row, Mapping) and isinstance(row.get("key"), str)
        )
    unknown = sorted(set(plan["keys"]) - known_keys)
    if unknown:
        raise ValueError(f"插件删除计划引用了活动索引中不存在的 key: {unknown[:5]}")
    if not any(plan[field] for field in fields):
        raise ValueError("插件删除计划没有选择任何角色、剧情或索引 key")
    return plan


def _overlay_derived_references(
    document: dict[str, Any] | None, known_files: set[str], game_root: Path
) -> set[str]:
    """递归找出存活 overlay 目录补丁引用的旧派生文件。"""
    if document is None:
        return set()
    references: set[str] = set()
    stack: list[Any] = [document.get("catalog")]
    while stack:
        value = stack.pop()
        if isinstance(value, Mapping):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str):
            relative = value.replace("\\", "/").removeprefix("derived/")
            candidate = f"derived/{relative}"
            if candidate not in known_files or candidate in references:
                continue
            references.add(candidate)
            if not candidate.lower().endswith(".json"):
                continue
            try:
                nested = json.loads((game_root / candidate).read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError, TypeError) as exc:
                raise ValueError(f"overlay 引用的派生 JSON 无法读取: {candidate}") from exc
            stack.append(nested)
    return references


def _dependency_closure(index: GenerationIndex, selected: set[str]) -> set[str]:
    """移除选中条目，并递归清理只被已删除条目依赖的孤儿。"""
    by_key = {entry.key: entry for entry in index.entries}
    removed = selected.intersection(by_key)
    dependencies = {entry.key: set(entry.depends_on) for entry in index.entries}
    dependents: dict[str, set[str]] = {}
    reference_counts: dict[str, int] = {}
    for entry in index.entries:
        for dependency in dependencies[entry.key]:
            dependents.setdefault(dependency, set()).add(entry.key)
            reference_counts[dependency] = reference_counts.get(dependency, 0) + 1
    queue = list(removed)
    while queue:
        key = queue.pop()
        for dependent in dependents.get(key, ()):
            if dependent not in removed:
                removed.add(dependent)
                queue.append(dependent)
        for dependency in dependencies[key]:
            if dependency not in by_key:
                continue
            reference_counts[dependency] -= 1
            if reference_counts[dependency] == 0 and dependency not in removed:
                removed.add(dependency)
                queue.append(dependency)
    return removed


def _overlay_file_paths(document: dict[str, Any] | None) -> list[str]:
    """收集存活 overlay 条目引用的文件路径。"""
    if document is None:
        return []
    paths: list[str] = []
    entries = document.get("entries")
    if not isinstance(entries, list):
        return paths
    for row in entries:
        if not isinstance(row, Mapping):
            continue
        files = row.get("files")
        if not isinstance(files, list):
            continue
        for item in files:
            if not isinstance(item, Mapping):
                continue
            path = item.get("path")
            if isinstance(path, str) and path:
                paths.append(path)
    return paths


def _filter_overlay(
    module: Any,
    document: dict[str, Any] | None,
    plan: dict[str, list[str]],
    generation: str,
) -> bytes | None:
    if document is None:
        return None
    filter_overlay = optional_capability(module, "filter_delete_overlay")
    if not callable(filter_overlay):
        raise ValueError("游戏模块未提供 filter_delete_overlay")
    filtered = filter_overlay(document, plan)
    if filtered is None:
        return None
    if not isinstance(filtered, Mapping):
        raise ValueError("filter_delete_overlay 必须返回对象或 None")
    payload = dict(filtered)
    if (
        payload.get("schema") != 1
        or payload.get("game") != document.get("game")
        or not isinstance(payload.get("entries"), list)
    ):
        raise ValueError("过滤后的 overlay 身份或 entries 字段无效")
    payload["generation"] = generation
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def delete_selected(
    library_root: str | Path,
    game: str,
    module: Any,
    delete_characters: list[str],
    delete_stories: list[str],
    *,
    on_progress=None,
    should_cancel=None,
    prune_keep: int = 3,
) -> str:
    """在同游戏锁内按插件计划删除内容并发布新代际。"""
    root = Path(library_root)
    writer: GenerationWriter | None = None
    committed = False
    with game_collection_lock(root, game):
        try:
            _check_cancelled(should_cancel)
            current = read_manifest(root)
            row = next((item for item in (current.games if current else []) if item.id == game), None)
            if row is None:
                raise ValueError(f"资源库没有已安装的游戏: {game}")
            if row.path != game or row.index != f"{game}/index/{row.generation}.json":
                raise ValueError("资源删除只支持当前活树版本化索引布局")
            game_root = active_game_root(root, game, manifest=current)
            if game_root != root / game:
                raise ValueError("活动游戏目录与版本化索引布局不一致")
            index_path = active_index_path(root, game, manifest=current)
            old_index = GenerationIndex.from_dict(
                json.loads(index_path.read_text(encoding="utf-8"))
            )
            if (old_index.schema, old_index.game, old_index.generation) != (
                SCHEMA, game, row.generation
            ):
                raise ValueError("活动索引身份与 manifest 不一致，拒绝删除")
            report = verify_generation(root, game, row.generation, index=old_index)
            if not report.ok:
                raise RuntimeError(
                    "删除前活动代际校验失败: " + summarize_failures(report.failures)
                )
            old_derived_files = _managed_derived_files(game_root)
            catalog = _read_json_file(game_root / "derived" / "catalog.json", "DOTABYSS 派生目录")
            overlay_path = _view_overlay_path(root, game)
            overlay = _read_json_file(overlay_path, "增量观看目录")
            if overlay is not None and (
                overlay.get("schema") != 1
                or overlay.get("game") != game
                or overlay.get("generation") != row.generation
                or not isinstance(overlay.get("entries"), list)
            ):
                raise ValueError("增量观看目录身份或 entries 字段与活动代际不匹配")
            plan_delete = optional_capability(module, "plan_delete")
            if not callable(plan_delete):
                raise ValueError(f"游戏 {game!r} 未提供资源删除选择器")
            plan = _validate_selection_plan(
                plan_delete(
                    delete_characters,
                    delete_stories,
                    old_index,
                    catalog,
                    overlay,
                    **(
                        {"generation_root": game_root}
                        if _supports_keyword(plan_delete, "generation_root")
                        else {}
                    ),
                ),
                old_index,
                overlay,
            )
            if not any(plan[field] for field in ("keys", "story_keys", "character_ids", "art_ids")):
                raise ValueError("删除选择没有匹配到活动角色或剧情")
            _notify(on_progress, "select", 1, 1, "活动代际校验通过，已展开删除计划")

            removed = _dependency_closure(old_index, set(plan["keys"]))
            effective_plan = {**plan, "keys": sorted(set(plan["keys"]) | removed)}
            entries = [entry for entry in old_index.entries if entry.key not in removed]
            generation = manifest.generation_id_next(root, game)
            writer = GenerationWriter(root, game, generation)
            # 旧索引已在上面整代校验过；登记它的文件元数据，发布前校验就能复用
            # 结论，不再对每个存活文件逐个 stat。
            writer.register_existing_index(old_index)
            new_index = GenerationIndex(SCHEMA, game, generation, old_index.source, entries)
            writer.write_index(new_index.source, new_index.entries)
            staged_paths = {item.path for item in writer.add_view_shards(new_index)}

            _check_cancelled(should_cancel)
            build_derived = optional_capability(module, "build_derived")
            if not callable(build_derived):
                raise ValueError(f"游戏 {game!r} 不支持删除后的派生目录重建")
            # 删除只减少条目，插件能复用上一代派生文档时不必整代重编译。
            rebuild_for_delete = optional_capability(module, "build_derived_for_delete")
            if callable(rebuild_for_delete):
                built = rebuild_for_delete(new_index, game_root)
            elif _supports_keyword(build_derived, "partial"):
                built = build_derived(new_index, game_root, partial=False)
            else:
                built = build_derived(new_index, game_root)
            # 与采集路径同一口径:只有声明 require_derived_identity 的插件
            # (例如 DOTABYSS)的派生文档才带完整 generation/source 身份;
            # TSKX 等插件的 book.json/story.json 只有 schema 与 source。
            require_identity = (
                optional_capability(module, "require_derived_identity") is True
            )
            payloads = _validate_derived_payloads(
                built, new_index, require_identity=require_identity
            )
            filter_artifacts = optional_capability(module, "filter_delete_artifacts")
            if not callable(filter_artifacts):
                raise ValueError(f"游戏 {game!r} 未提供 filter_delete_artifacts")
            payloads = _validate_derived_payloads(
                filter_artifacts(payloads, effective_plan), new_index,
                require_identity=require_identity,
            )
            staged_paths.update(item.path for item in _stage_derived(writer, payloads))

            overlay_bytes = _filter_overlay(module, overlay, effective_plan, generation)
            filtered_overlay = (
                json.loads(overlay_bytes.decode("utf-8"))
                if overlay_bytes is not None else None
            )
            if overlay is not None:
                if overlay_bytes is None:
                    writer.remove_derived(["derived/view/overlay.json"])
                else:
                    staged_paths.add(
                        writer.stage_derived(
                            "derived/view/overlay.json", overlay_bytes
                        ).path
                    )

            staged_paths.update(
                _overlay_derived_references(filtered_overlay, old_derived_files, game_root)
            )
            overlay_files = _overlay_file_paths(filtered_overlay)
            staged_paths.update(
                path.replace("\\", "/")
                for path in overlay_files
                if path.replace("\\", "/").startswith("derived/")
            )
            # 刚被移出 overlay 的按需素材不在任何索引里；差集回收不会自己发现
            # 它们，显式列为可回收候选，仍被保留索引引用时 plan_gc 会跳过。
            surviving_overlay = {
                path.replace("\\", "/") for path in overlay_files
            }
            reclaim_assets = sorted({
                path.replace("\\", "/")
                for path in _overlay_file_paths(overlay)
                if path.replace("\\", "/").startswith("assets/")
                and path.replace("\\", "/") not in surviving_overlay
            })
            obsolete = old_derived_files - staged_paths
            writer.remove_derived(sorted(obsolete))
            _notify(on_progress, "merge", 1, 1, f"删除 {len(removed)} 条索引资源并重建派生目录")
            report = writer.verify_staging(trusted_existing=True)
            if not report.ok:
                raise RuntimeError(
                    "资源删除发布前校验失败: " + summarize_failures(report.failures)
                )
            # 依赖闭包只用内存索引判定，不再重解析索引、重走整棵树。
            dependency_report = check_index_dependencies(new_index)
            if not dependency_report.ok:
                raise RuntimeError(
                    "资源删除后的依赖闭包校验失败: "
                    + summarize_failures(dependency_report.failures)
                )
            _check_cancelled(should_cancel)
            writer.commit(new_index, report=report)
            committed = True
            writer.materialize_derived()
            _notify(on_progress, "publish", 1, 1, f"已提交代际 {generation}")

            if prune_keep > 0:
                _notify(on_progress, "prune", 1, 1, "回收旧代际")
                gc_plan = plan_gc(
                    root, game, keep_index=prune_keep, active_index=new_index,
                    extra_assets=[
                        path for path in overlay_files
                        if path.replace("\\", "/").startswith("assets/")
                    ],
                    trusted_indexes=True,
                    reclaim_assets=reclaim_assets,
                )
                apply_gc(root, gc_plan, lock_held=True, active_index=new_index, trusted=True)
            _notify(on_progress, "publish", 1, 1, f"已发布删除结果 {generation}")
            return generation
        except BaseException as error:
            if writer is not None and not committed:
                try:
                    writer.abort()
                except BaseException as cleanup_error:
                    raise RuntimeError(
                        f"资源删除失败且派生暂存清理失败: {cleanup_error}"
                    ) from error
            raise
