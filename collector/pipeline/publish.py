"""发布前的可选产物：观看层扩展、代际产物与派生文档。"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from collector.pipeline.derived import _stage_derived, _validate_derived_payloads
from collector.pipeline.io import _ensure_unique_keys
from collector.pipeline.model import _supports_keyword
from core.library.schema import GenerationIndex, IndexEntry
from core.library.writer import GenerationWriter
from core.module import optional_capability


def apply_viewer_ext(
    module: Any,
    entries: list[IndexEntry],
    writer: GenerationWriter,
) -> list[IndexEntry]:
    """调用模块的观看层扩展钩子，并把生成的文档登记为索引条目。"""
    build_viewer_ext = getattr(module, "build_viewer_ext", None)
    viewer_ext = build_viewer_ext(entries) if build_viewer_ext is not None else None
    if viewer_ext is None:
        return entries
    payload = (json.dumps(viewer_ext, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    writer.add_viewer_ext(f"{viewer_ext['id']}.json", payload)
    derived = writer.viewer_ext_entry()
    # 重建文档直接按 key 替换，不复用普通素材的 (key, role) 合并键。
    entries = [entry for entry in entries if entry.key != derived.key]
    entries.append(derived)
    referenced_keys = {
        key
        for group in viewer_ext["pictureBook"]["groups"]
        for key in (group["image"], group["thumb"])
        if key is not None
    }
    for entry in entries:
        if entry.key in referenced_keys:
            entry.ext = {"id": viewer_ext["id"], "min_version": viewer_ext["version"]}
    return entries


def apply_generation_artifacts(
    module: Any,
    entries: list[IndexEntry],
    index: GenerationIndex,
    writer: GenerationWriter,
    previous_index: GenerationIndex | None,
    chapters: Iterable[str] | None = None,
) -> list[IndexEntry]:
    """调用模块的代际产物钩子，校验元数据并合并进候选索引。

    Args:
        module: 游戏模块。
        entries: 候选索引条目。
        index: 候选代际索引。
        writer: 代际写入事务。
        previous_index: 上一代索引；首次采集为 ``None``。
        chapters: 本次涉及的剧情章节；钩子接受时传入，用于只重编这些章节。
    """
    build_generation_artifacts = getattr(module, "build_generation_artifacts", None)
    if not callable(build_generation_artifacts):
        return entries
    kwargs: dict[str, Any] = {"previous_index": previous_index}
    if chapters is not None and _supports_keyword(
        build_generation_artifacts, "chapters"
    ):
        kwargs["chapters"] = chapters
    artifacts = build_generation_artifacts(index, writer.staging_dir, **kwargs)
    if not isinstance(artifacts, Mapping):
        raise ValueError("generation artifact hook 必须返回路径到产物的映射")
    replace_tags = getattr(module, "generation_artifact_replace_tags", ())
    if not isinstance(replace_tags, (list, tuple, set, frozenset)) or any(
        not isinstance(tag, str) or not tag for tag in replace_tags
    ):
        raise ValueError("generation_artifact_replace_tags 必须是非空标签集合")
    replacement_tags = set(replace_tags)
    if replacement_tags:
        entries = [
            entry for entry in entries
            if not replacement_tags.intersection(entry.tags)
        ]
    for relative, metadata in sorted(artifacts.items(), key=lambda item: str(item[0])):
        if not isinstance(relative, str) or not isinstance(metadata, Mapping):
            raise ValueError("generation artifact 条目格式无效")
        payload_data = metadata.get("data")
        if not isinstance(payload_data, bytes) or not payload_data:
            raise ValueError(f"generation artifact 内容必须是非空 bytes: {relative!r}")
        file = writer.stage_derived(relative, payload_data, "text")
        tags = metadata.get("tags", [])
        source_bundles = metadata.get("source_bundles", [])
        depends_on = metadata.get("depends_on", [])
        ext = metadata.get("ext", {})
        if (
            not isinstance(tags, list)
            or any(not isinstance(tag, str) or not tag for tag in tags)
            or not isinstance(source_bundles, list)
            or not isinstance(depends_on, list)
            or not isinstance(ext, Mapping)
        ):
            raise ValueError(f"generation artifact 元数据格式无效: {relative!r}")
        entries.append(IndexEntry(
            key=file.path,
            kind=str(metadata.get("kind") or "other"),
            group=str(metadata.get("group") or ""),
            tags=list(tags),
            files=[file],
            source_bundles=[dict(ref) for ref in source_bundles],
            depends_on=list(depends_on),
            complete=metadata.get("complete") is True,
            ext=dict(ext),
        ))
    entries.sort(key=lambda entry: entry.key)
    _ensure_unique_keys(entries)
    return entries


def stage_derived_documents(
    module: Any,
    index: GenerationIndex,
    writer: GenerationWriter,
    selected: list[dict[str, Any]],
    previous_index: GenerationIndex | None,
    full_rebuild: bool,
    require_derived_identity: bool,
) -> None:
    """调用模块的派生文档钩子，把产物写入暂存区。"""
    build_derived = optional_capability(module, "build_derived")
    if require_derived_identity and not callable(build_derived):
        raise ValueError("严格 DOTABYSS 模块缺少 build_derived(index, generation_root)")
    if not callable(build_derived):
        return
    # 局部下载建立在已有代际上：让插件保留上一代已能播放的剧情程序，
    # 只把本次新下载的内容合并进去。整代重建或首次采集不合并。
    derived_partial = previous_index is not None and not full_rebuild
    derived_kwargs: dict[str, Any] = {}
    if derived_partial and _supports_keyword(build_derived, "chapters"):
        # 只把本次选中的剧情脚本键交给派生钩子，单章下载不再重编译整份目录。
        chapters = sorted({
            str(item.get("key", ""))
            for item in selected
            if str(item.get("kind") or "") == "story" and item.get("key")
        })
        if chapters:
            derived_kwargs["chapters"] = chapters
    if _supports_keyword(build_derived, "partial"):
        built = build_derived(
            index, writer.staging_dir, partial=derived_partial, **derived_kwargs
        )
    else:
        built = build_derived(index, writer.staging_dir)
    derived_payloads = _validate_derived_payloads(
        built, index, require_derived_identity
    )
    _stage_derived(writer, derived_payloads)
