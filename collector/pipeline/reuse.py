"""复用旧代际条目并组装新索引记录。"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from collector.pipeline.errors import DuplicateKeys
from collector.pipeline.model import (
    GenerationIndex,
    GenerationWriter,
    LibraryFile,
    normalize_relative,
)
from collector.unity import ExportResult
from core.library.schema import IndexEntry
from core.module import optional_capability


def _reuse_old_entries(writer: GenerationWriter, old: GenerationIndex) -> list[IndexEntry]:
    """复用旧索引的文件记录，不读取或复制既有文件字节。

    Args:
        writer: 新活树写入事务。
        old: 已通过快速完整性校验的旧索引。

    Returns:
        list[IndexEntry]: 文件路径已指向新代际的旧条目副本。

    Raises:
        ValueError: 旧索引身份或同路径元数据冲突。

    复杂度:
        时间/空间 O(旧索引条目数 + 文件记录数)。
    """
    writer.register_existing_index(old)
    copied: list[IndexEntry] = []
    for entry in old.entries:
        copied_entry = IndexEntry(
            entry.key, entry.kind, entry.group, list(entry.tags), list(entry.files),
            [dict(ref) for ref in entry.source_bundles], list(entry.depends_on),
            entry.complete, dict(entry.ext), list(entry.closure_issues),
        )
        copied.append(copied_entry)
    return copied


def _reusable_entries(
    game_root: Path,
    old: GenerationIndex,
    selected: list[dict[str, Any]],
) -> dict[str, IndexEntry]:
    """找出可以整条沿用、无需重新解析包的旧条目。

    判定要求全部成立,任何一条不满足都退回重新导出:

    - 旧条目 ``complete`` 且有文件;
    - 旧条目首个文件的角色等于清单里的角色(角色变了产物就会变);
    - 双方记录的主 bundle 名与 SHA-256 完全一致,且新清单的每个引用都带摘要
      (摘要缺失时无法证明包没变);
    - 分类结果没变(``kind`` 决定素材落盘目录,kind 变了必须重新落盘);
    - 清单没有未解决的闭包问题;
    - 旧索引记录的每个文件在活树里存在且字节数与索引一致。

    文件存在性用 ``stat`` 而不是哈希:发布前的 ``verify_staging`` 对复用文件也
    只查存在与字节数,这里保持同一口径,避免为了复用把十几 GB 全部重算一遍。

    Args:
        game_root: 当前游戏活树根目录(``<library_root>/<game>``)。
        old: 已通过快速校验的旧索引。
        selected: 本次范围命中的下载清单条目。

    Returns:
        dict[str, IndexEntry]: 资源键到可复用旧条目;未命中的键需要重新导出。

    复杂度:
        时间 O(选中条目数 + 复用文件数),空间 O(可复用条目数)。
    """
    old_by_key = {entry.key: entry for entry in old.entries}
    reusable: dict[str, IndexEntry] = {}
    for item in selected:
        key = str(item.get("key", ""))
        role = str(item.get("role", ""))
        old_entry = old_by_key.get(key)
        if old_entry is None or key in reusable:
            continue
        if not old_entry.complete or not old_entry.files:
            continue
        if old_entry.files[0].role != role or old_entry.kind != str(item.get("kind", "")):
            continue
        if item.get("closure_issues"):
            continue
        new_refs = [
            (str(ref.get("name", "")), str(ref.get("sha256", "")))
            for ref in item.get("bundle_refs", [])
        ]
        old_refs = [
            (str(ref.get("name", "")), str(ref.get("sha256", "")))
            for ref in old_entry.source_bundles
        ]
        if not new_refs or any(not sha for _, sha in new_refs) or new_refs != old_refs:
            continue
        if not all(_library_file_present(game_root, f) for f in old_entry.files):
            continue
        reusable[key] = old_entry
    return reusable


def _library_file_present(game_root: Path, library_file: LibraryFile) -> bool:
    """旧索引文件在当前活树里是否存在且字节数一致。

    Args:
        game_root: 当前游戏活树根目录。
        library_file: 旧索引里的文件记录(路径相对游戏根)。

    Returns:
        bool: 存在、是普通文件、字节数与记录一致时为 ``True``。

    复杂度:
        时间/空间 O(1)(一次 ``stat``)。
    """
    try:
        relative = normalize_relative(library_file.path)
    except (TypeError, ValueError):
        return False
    target = game_root.joinpath(*relative.split("/"))
    try:
        metadata = os.stat(target, follow_symlinks=False)
        return stat.S_ISREG(metadata.st_mode) and metadata.st_size == library_file.bytes
    except OSError:
        return False


def _refresh_roles(entries: list[dict[str, Any]], module: Any) -> None:
    """按当前分类器对齐选中条目的角色。

    下载清单里的 ``role`` 是生成清单那一刻的分类结果。分类口径升级后,旧清
    单里的角色会让新导出分支永远轮不到(``.otf`` 从 ``other`` 改成 ``font``
    就是这种情况),重新采集也导不出。``kind`` 由 :func:`_refresh_kinds` 负责,
    角色同理需要对齐。只对齐**本次选中**的条目,且只有显式声明
    ``refresh_roles_from_classifier`` 的模块才做,避免影响按本机快照生成清单的
    游戏。

    Args:
        entries: ``_select_entries`` 选中的条目(就地修改)。
        module: 已解析的游戏模块。

    Returns:
        None.

    复杂度:
        时间 O(N × 单键分类开销),空间 O(1)。
    """
    if optional_capability(module, "refresh_roles_from_classifier") is not True:
        return
    classify = module.classify
    for entry in entries:
        info = classify(str(entry.get("key", "")))
        role = str((info or {}).get("role") or "")
        if role:
            entry["role"] = role


def _refresh_kinds(
    entries: list[IndexEntry], classify: Callable[[str], dict[str, Any] | None]
) -> list[IndexEntry]:
    """按当前游戏分类器重算每个条目的 kind。

    合并进来的旧条目不会因为新采集而被重写，所以分类口径升级后必须在这里对齐，
    否则旧 kind 会一直留在新代际里。只改 kind：group 与 tags 不动，避免顺带改动
    与本次口径无关的字段。

    Args:
        entries: 待刷新的条目（本次导出的 + 从旧代际合并进来的）。
        classify: 游戏模块的分类函数，返回含 ``kind`` 的字典或 ``None``。

    Returns:
        list[IndexEntry]: kind 已按当前口径对齐的条目；分类器判定不了（返回
        ``None``，例如派生的观看扩展文档）的条目原样保留。

    复杂度:
        时间 O(N × 单键分类开销)，空间 O(N)，N 为条目数。
    """
    refreshed: list[IndexEntry] = []
    for entry in entries:
        info = classify(entry.key)
        kind = str(info["kind"]) if info and info.get("kind") else entry.kind
        refreshed.append(entry if kind == entry.kind else replace(entry, kind=kind))
    return refreshed


def _ensure_unique_keys(entries: list[IndexEntry]) -> None:
    """确认组装后的索引里没有同 key 的重复条目。

    观看层按 key 唯一校验（重复 key 会让整个库打不开），所以这里宁可让采集失败，
    也不发布一个打不开的代际。真正同 key 多角色属于数据异常，应当被看见。

    Args:
        entries: 即将写入新代际的条目。

    Raises:
        DuplicateKeys: 存在重复 key；消息里列出前若干个。

    复杂度:
        时间 O(N)，空间 O(N)，N 为条目数。
    """
    seen: set[str] = set()
    duplicates: list[str] = []
    for entry in entries:
        if entry.key in seen and entry.key not in duplicates:
            duplicates.append(entry.key)
        seen.add(entry.key)
    if duplicates:
        sample = "、".join(duplicates[:5])
        raise DuplicateKeys(f"索引里出现重复 key:{sample}(共 {len(duplicates)} 个)")


def _assemble_entries(
    selected: list[dict[str, Any]],
    exports: ExportResult,
    writer: GenerationWriter,
    old_entries: list[IndexEntry],
    prewritten_files: Mapping[tuple[str, str], list[LibraryFile]] | None = None,
    reused_files: Mapping[str, list[LibraryFile]] | None = None,
) -> list[IndexEntry]:
    """组装并重算新代际的全部索引条目。

    条目身份由计划角色决定：同一资源键下计划外的附加文件（例如模块从立绘预制体
    导出的分层 PNG）并入该键的主条目，不另起一条，因此 ``files[0]`` 仍是计划角色，
    观看层按 key 唯一校验时不会撞车。

    Args:
        selected: 本次范围条目。
        exports: 导出结果。
        writer: 当前代际写入事务。
        old_entries: 合并进来的旧条目。
        prewritten_files: 可选的按 ``(key, role)`` 分组的已写入素材文件；用于流式采集。
        reused_files: 可选的按 key 分组、直接从旧索引沿用的文件记录；命中时该键
            不再读取导出结果（增量采集跳过未变化条目的导出）。

    Returns:
        list[IndexEntry]: 按稳定键排序且 complete 已重算的条目。

    Raises:
        OSError: 导出文件写入失败。
        core.library.paths.UnsafePath: 素材路径字段非法。
        core.library.writer.CollisionError: 资源桶发生摘要前缀碰撞。

    复杂度:
        时间 O(N log N + N × F + 写入字节数)，空间 O(N + F)，N 为条目数、F 为导出文件数。
    """
    def entry_role(entry: IndexEntry) -> str:
        """从已落地文件取得索引条目的角色。

        Args:
            entry: 待读取角色的库索引条目。

        Returns:
            str: 首个库文件角色；没有文件时返回空串。

        Raises:
            无。

        复杂度:
            时间/空间 O(1)。
        """
        return entry.files[0].role if entry.files else ""

    # 派生文档只有固定 key，不能因文件角色变化被当成第二条素材；普通素材规则不变。
    derived_by_key: dict[str, IndexEntry] = {
        entry.key: entry for entry in old_entries if "viewer-ext" in entry.tags
    }
    # 本次重新选中的键以新导出为准：旧条目不论有无文件、角色是否变化都由新条目取代。
    # 否则“旧条目无文件、新导出有了文件”会按 (key, role) 分裂成两条同键条目。
    reselected_keys = {str(item.get("key", "")) for item in selected}
    # IndexEntry 不重复声明 role；已有文件条目的 role 可由 LibraryFile 直接取得。
    entries_by_key_role: dict[tuple[str, str], IndexEntry] = {
        (entry.key, entry_role(entry)): entry for entry in old_entries
        if "viewer-ext" not in entry.tags and entry.key not in reselected_keys
    }
    files_by_key_role: dict[tuple[str, str], list[LibraryFile]] = {
        key: list(files) for key, files in (prewritten_files or {}).items()
    }
    for key, role, original_name, data in exports.files:
        source = next((item for item in selected if item.get("key") == key and item.get("role") == role), None)
        if source is None:
            # 计划外角色（模块派生的分层图等）沿用同键条目的 kind 落盘。
            source = next((item for item in selected if item.get("key") == key), None)
        if source is not None:
            file = writer.add_file(str(source["kind"]), role, original_name, data)
            files_by_key_role.setdefault((key, role), []).append(file)
    # 每个键只认一个计划角色；其余角色是该键的附加文件，并入主条目，避免同 key
    # 出现两条索引（观看层按 key 唯一校验，重复会让整个库打不开）。
    planned_roles: dict[str, str] = {}
    for item in selected:
        planned_roles.setdefault(str(item.get("key", "")), str(item.get("role", "")))
    extras_by_key: dict[str, list[LibraryFile]] = {}
    for (extra_key, extra_role), extra_files in files_by_key_role.items():
        if planned_roles.get(extra_key, extra_role) != extra_role:
            extras_by_key.setdefault(extra_key, []).extend(extra_files)
    failure_keys = {
        (str(item.get("key")), str(item.get("role")))
        for item in selected
        for failure in exports.failures
        if failure.startswith(str(item.get("key")) + ":")
    }
    not_exportable = set(exports.not_exportable)
    reused_files = reused_files or {}
    for item in selected:
        key, role = str(item["key"]), str(item["role"])
        if key in reused_files:
            # 增量采集:条目与它的包都没变,直接沿用旧索引的文件记录,不再解析包。
            files = list(reused_files[key])
        else:
            files = list(files_by_key_role.get((key, role), []))
            if planned_roles.get(key) == role:
                files.extend(extras_by_key.get(key, []))
        closure = list(item.get("closure_issues", []))
        entry = IndexEntry(
            key=key,
            kind=str(item["kind"]),
            group=str(item.get("group", "")),
            tags=list(item.get("tags", [])),
            files=files,
            source_bundles=[
                {"name": str(ref.get("name", "")), "sha256": str(ref.get("sha256", ""))}
                for ref in item.get("bundle_refs", [])
            ],
            depends_on=list(item.get("depends_on", [])),
            complete=False,
            ext={},
            closure_issues=closure,
        )
        if "viewer-ext" in entry.tags:
            derived_by_key[key] = entry
        else:
            # 身份按"导出后的角色"算:没有文件就没有角色。若这里用清单里的 role，
            # 同一个键重新采集时会与旧的无文件条目分裂成两条，而观看层按 key 唯一
            # 校验，整个库都会打不开。
            entries_by_key_role[(key, entry_role(entry))] = entry
    entries = [*entries_by_key_role.values(), *derived_by_key.values()]
    key_set = {entry.key for entry in entries}
    for entry in entries_by_key_role.values():
        role = entry_role(entry)
        failed = (entry.key, role) in failure_keys or entry.key in not_exportable
        closure = entry.closure_issues
        entry.complete = bool(entry.files) and not failed and not closure and all(
            dependency in key_set for dependency in entry.depends_on
        )
    return sorted(entries, key=lambda entry: (entry.key, entry_role(entry), entry.kind))
