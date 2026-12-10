"""活树采集事务的合并、提交顺序与失败保留测试。"""

import json
import os
from pathlib import Path

import pytest

from collector.pipeline import Scope, _library_file_present, collect
from collector.pipeline import reuse as pipeline_reuse
from collector.unity import ExportResult
from core.library import manifest
from core.library.layout import active_index_path
from core.library.schema import LibraryFile
from core.library.verify import verify_generation
from core.library.writer import GenerationWriter


class _Module:
    """提供确定性 bundle 导出，避免测试依赖外部资源或网络。"""

    GAME_ID = "tskx"

    def __init__(self, *, fail_derived=False):
        self.fail_derived = fail_derived

    def fetch_bundle(self, ref, *, cache_dir, source, opener):
        """返回固定 bundle 字节。"""
        return b"bundle"

    def export_bundle(self, raw, entries):
        """为每个计划项返回相同的确定性素材。"""
        return ExportResult(
            files=[
                (entry["key"], entry["role"], "asset.png", b"asset-bytes")
                for entry in entries
            ]
        )

    def known_sections(self):
        """返回测试清单使用的段名。"""
        return ["assets"]

    def classify(self, key):
        """返回测试素材的 kind。"""
        return {"kind": "bg"}

    def build_derived(self, index, generation_root):
        """返回一份可跟踪的派生文件，或模拟构建错误。"""
        if self.fail_derived:
            raise RuntimeError("derived build failed")
        return {"catalog.json": b"derived"}


class _PartialModule(_Module):
    """记录派生钩子收到的 partial 参数。"""

    def __init__(self):
        super().__init__()
        self.partials = []

    def build_derived(self, index, generation_root, *, partial=False):
        """记录本轮是否为局部下载。"""
        self.partials.append(partial)
        return super().build_derived(index, generation_root)


class _ChaptersModule(_PartialModule):
    """记录派生钩子收到的章节过滤参数。"""

    def __init__(self):
        super().__init__()
        self.chapters = []

    def classify(self, key):
        """剧情脚本键分类为 story，其余沿用基类。"""
        if key == "hmr_test":
            return {"kind": "story"}
        return super().classify(key)

    def build_derived(self, index, generation_root, *, partial=False, chapters=None):
        """记录本次要编译的章节。"""
        self.chapters.append(list(chapters) if chapters is not None else None)
        return super().build_derived(index, generation_root, partial=partial)


def _download_index(path):
    """写入一条可由测试模块导出的下载清单。"""
    path.write_text(
        json.dumps({
            "schema": 1,
            "game": "tskx",
            "source_asset_version": "v1",
            "catalog_hash": "h",
            "entries": [{
                "key": "Assets/test.asset",
                "kind": "bg",
                "section": "assets",
                "group": "all",
                "role": "texture",
                "tags": [],
                "bundle_refs": [{"name": "bundle"}],
                "depends_on": [],
            }],
        }),
        encoding="utf-8",
    )
    return path


def _collect(root, index_path, report_path, module, *, scope=None, **kwargs):
    """运行一次不依赖网络的采集。"""
    return collect(
        root,
        "tskx",
        scope if scope is not None else Scope(),
        "https://example.invalid/",
        root / "cache",
        index_path,
        report_path=report_path,
        module=module,
        prune_keep=0,
        **kwargs,
    )


def test_collect_passes_partial_flag_to_derived_builder(tmp_path):
    """首次采集不合并；已有代际的增量采集标记为局部下载。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    module = _PartialModule()

    _collect(library, index_path, report_path, module)
    _collect(library, index_path, report_path, module)

    assert module.partials == [False, True]


def test_collect_passes_selected_story_chapters_to_derived_builder(tmp_path):
    """剧情任务把本次选中的脚本键交给支持 chapters 的派生钩子。"""
    library = tmp_path / "library"
    library.mkdir()
    report_path = tmp_path / "coverage.json"
    module = _ChaptersModule()
    _collect(library, _download_index(tmp_path / "download.json"), report_path, module)

    story_index = tmp_path / "story.json"
    story_index.write_text(
        json.dumps({
            "schema": 1,
            "game": "tskx",
            "source_asset_version": "v1",
            "catalog_hash": "h",
            "entries": [{
                "key": "hmr_test",
                "kind": "story",
                "section": "story-script",
                "group": "story",
                "role": "text",
                "tags": [],
                "bundle_refs": [{"name": "bundle"}],
                "depends_on": [],
            }],
        }),
        encoding="utf-8",
    )
    _collect(
        library,
        story_index,
        report_path,
        module,
        scope=Scope(keys=("hmr_test",), limit=0, quality="all", layer="all"),
    )

    assert module.chapters == [None, ["hmr_test"]]


def test_second_collect_does_not_read_existing_assets(tmp_path, monkeypatch):
    """增量采集复用旧索引记录时不读取活树资产内容。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    module = _Module()
    _collect(library, index_path, report_path, module)

    asset_root = library / "tskx" / "assets"
    original_read_bytes = type(asset_root).read_bytes

    def reject_asset_reads(path):
        if asset_root in path.parents or path == asset_root:
            raise AssertionError(f"incremental merge read asset bytes: {path}")
        return original_read_bytes(path)

    monkeypatch.setattr(type(asset_root), "read_bytes", reject_asset_reads)
    result = _collect(library, index_path, report_path, module)

    assert result.generation == "g0002"
    assert result.entries[0].files[0].bytes == len(b"asset-bytes")


def test_second_collect_reuses_unchanged_entries_without_export(
    tmp_path, monkeypatch
):
    """包与角色都没变时,第二次采集不下载、不解包、不导出。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    module = _Module()
    first = _collect(library, index_path, report_path, module)

    def boom(*_args, **_kwargs):
        raise AssertionError("unchanged entry should not be downloaded or exported")

    monkeypatch.setattr(module, "fetch_bundle", boom)
    monkeypatch.setattr(module, "export_bundle", boom)
    second = _collect(library, index_path, report_path, module)

    assert second.generation == "g0002"
    assert second.entries[0].complete is True
    assert second.entries[0].files == first.entries[0].files


def test_collect_reports_validation_message_before_publish(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    events = []

    _collect(
        library,
        _download_index(tmp_path / "download.json"),
        tmp_path / "coverage.json",
        _Module(),
        on_progress=events.append,
    )

    validation = next(event for event in events if "校验活树文件" in event.message)
    assert validation.phase == "merge"
    assert validation.total == 1
    assert validation.percent == 95.0


def test_library_file_present_uses_one_nofollow_stat(tmp_path, monkeypatch):
    target = tmp_path / "assets" / "one.bin"
    target.parent.mkdir()
    target.write_bytes(b"payload")
    (tmp_path / "assets" / "directory").mkdir()
    link = tmp_path / "assets" / "link.bin"
    try:
        link.symlink_to(target)
        has_symlink = True
    except (OSError, NotImplementedError):
        has_symlink = False

    original_stat = os.stat
    calls = []

    def counted_stat(path, *args, **kwargs):
        calls.append(kwargs.get("follow_symlinks"))
        return original_stat(path, *args, **kwargs)

    def reject_path_check(*_args, **_kwargs):
        raise AssertionError("Path.is_file/stat 不应被调用")

    monkeypatch.setattr(pipeline_reuse.os, "stat", counted_stat)
    monkeypatch.setattr(Path, "is_file", reject_path_check)
    monkeypatch.setattr(Path, "stat", reject_path_check)

    assert _library_file_present(
        tmp_path, LibraryFile("assets/one.bin", "data", len(b"payload"), "hash")
    )
    assert not _library_file_present(
        tmp_path, LibraryFile("assets/one.bin", "data", 1, "hash")
    )
    assert not _library_file_present(
        tmp_path, LibraryFile("assets/directory", "data", 0, "hash")
    )
    assert not _library_file_present(
        tmp_path, LibraryFile("assets/missing.bin", "data", 0, "hash")
    )
    if has_symlink:
        assert not _library_file_present(
            tmp_path, LibraryFile("assets/link.bin", "data", len(b"payload"), "hash")
        )

    assert calls == [False] * (4 + int(has_symlink))


def test_force_export_rebuilds_unchanged_entries(tmp_path):
    """force_export 跳过旧条目复用，即使包与角色都没变也重新导出。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    module = _Module()
    _collect(library, index_path, report_path, module)
    calls = []
    original_export = module.export_bundle

    def counted_export(raw, entries):
        calls.append([entry["key"] for entry in entries])
        return original_export(raw, entries)

    module.export_bundle = counted_export
    second = _collect(library, index_path, report_path, module, force_export=True)

    assert calls == [["Assets/test.asset"]]
    assert second.generation == "g0002"
    assert second.entries[0].complete is True


def test_changed_bundle_forces_re_export(tmp_path, monkeypatch):
    """清单里的 bundle 摘要变化时该条目必须重新导出,不能沿用旧文件。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    module = _Module()
    _collect(library, index_path, report_path, module)

    doc = json.loads(index_path.read_text(encoding="utf-8"))
    doc["entries"][0]["bundle_refs"][0]["sha256"] = "0" * 64
    index_path.write_text(json.dumps(doc), encoding="utf-8")
    calls = []
    original_export = module.export_bundle

    def counting_export(raw, entries):
        calls.append(len(entries))
        return original_export(raw, entries)

    monkeypatch.setattr(module, "export_bundle", counting_export)
    monkeypatch.setattr(module, "fetch_bundle", lambda *a, **k: b"bundle-v2")
    result = _collect(library, index_path, report_path, module)

    assert calls == [1]
    assert result.entries[0].complete is True


def test_missing_object_keeps_entry_incomplete_without_failing_round(tmp_path):
    """包里确实不存在的对象只让该条目不完整,整轮仍然发布。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    doc = json.loads(index_path.read_text(encoding="utf-8"))
    doc["entries"].append({
        "key": "Assets/missing.txt",
        "kind": "bg",
        "section": "assets",
        "group": "all",
        "role": "text",
        "tags": [],
        "bundle_refs": [{"name": "bundle"}],
        "depends_on": [],
    })
    index_path.write_text(json.dumps(doc), encoding="utf-8")

    class _MissingModule(_Module):
        def export_bundle(self, raw, entries):
            files = [
                (entry["key"], entry["role"], "asset.png", b"asset-bytes")
                for entry in entries
                if entry["key"] != "Assets/missing.txt"
            ]
            missing = [
                f"{entry['key']}: 未找到 TextAsset 'missing'"
                for entry in entries
                if entry["key"] == "Assets/missing.txt"
            ]
            return ExportResult(files=files, missing=missing)

    result = _collect(library, index_path, report_path, _MissingModule())
    by_key = {entry.key: entry for entry in result.entries}

    assert by_key["Assets/missing.txt"].complete is False
    assert by_key["Assets/test.asset"].complete is True
    assert "Assets/missing.txt" in json.loads(
        report_path.read_text(encoding="utf-8")
    )["not_playable"]


def test_commit_occurs_after_index_write_and_before_derived_materialize(
    tmp_path, monkeypatch
):
    """索引落盘后提交清单，提交成功后才物化派生文件。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    events = []
    original_write_index = GenerationWriter.write_index
    original_commit = GenerationWriter.commit
    original_materialize = GenerationWriter.materialize_derived

    def write_index(writer, *args, **kwargs):
        result = original_write_index(writer, *args, **kwargs)
        events.append("index_written")
        return result

    def commit(writer, *args, **kwargs):
        result = original_commit(writer, *args, **kwargs)
        events.append("manifest_committed")
        return result

    def materialize(writer, *args, **kwargs):
        events.append("derived_materialized")
        return original_materialize(writer, *args, **kwargs)

    monkeypatch.setattr(GenerationWriter, "write_index", write_index)
    monkeypatch.setattr(GenerationWriter, "commit", commit)
    monkeypatch.setattr(GenerationWriter, "materialize_derived", materialize)

    _collect(library, index_path, tmp_path / "coverage.json", _Module())

    assert events.index("index_written") < events.index("manifest_committed")
    assert events.index("manifest_committed") < events.index("derived_materialized")
    assert (library / "tskx" / "derived" / "catalog.json").read_bytes() == b"derived"


def test_failed_derived_build_keeps_previous_index_active(tmp_path):
    """新索引已写入但派生构建失败时，旧清单指针与索引仍可用。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    first = _collect(library, index_path, report_path, _Module())
    previous_index = active_index_path(library, "tskx").read_bytes()

    with pytest.raises(RuntimeError, match="derived build failed"):
        _collect(library, index_path, report_path, _Module(fail_derived=True))

    active = manifest.read_manifest(library).games[0]
    assert active.generation == first.generation
    assert active_index_path(library, "tskx").read_bytes() == previous_index
    assert verify_generation(library, "tskx", first.generation).ok
    assert not (library / "tskx" / ".next").exists()


def test_materialize_failure_keeps_committed_index_and_recovers_next_run(
    tmp_path, monkeypatch
):
    """清单提交后的派生物化失败不回滚索引，下一轮先恢复暂存文件。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _download_index(tmp_path / "download.json")
    report_path = tmp_path / "coverage.json"
    original_materialize = GenerationWriter.materialize_derived
    failed_once = False

    def fail_first_materialize(writer):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError("materialize failed")
        return original_materialize(writer)

    monkeypatch.setattr(GenerationWriter, "materialize_derived", fail_first_materialize)

    with pytest.raises(OSError, match="materialize failed"):
        _collect(library, index_path, report_path, _Module())

    active = manifest.read_manifest(library).games[0]
    assert active.generation == "g0001"
    assert active_index_path(library, "tskx").is_file()
    assert (library / "tskx" / ".next" / "derived" / "catalog.json").is_file()

    result = _collect(library, index_path, report_path, _Module())

    assert result.generation == "g0002"
    assert manifest.read_manifest(library).games[0].generation == "g0002"
    assert (library / "tskx" / "derived" / "catalog.json").read_bytes() == b"derived"
    assert not (library / "tskx" / ".next").exists()
    assert verify_generation(library, "tskx", "g0002").ok


def test_retry_after_failed_commit_allocates_a_new_index_for_changed_content(
    tmp_path, monkeypatch
):
    """清单提交失败留下的索引不得阻塞内容变化后的重试。"""
    library = tmp_path / "library"
    library.mkdir()
    original_path = _download_index(tmp_path / "original.json")
    changed_path = _download_index(tmp_path / "changed.json")
    changed_doc = json.loads(changed_path.read_text(encoding="utf-8"))
    changed_doc["entries"][0]["key"] = "Assets/changed.asset"
    changed_path.write_text(json.dumps(changed_doc), encoding="utf-8")
    report_path = tmp_path / "coverage.json"
    _collect(library, original_path, report_path, _Module())

    real_commit = manifest.commit
    attempts = 0

    def fail_first_commit(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("synthetic manifest failure")
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(manifest, "commit", fail_first_commit)
    with pytest.raises(OSError, match="synthetic manifest failure"):
        _collect(library, changed_path, report_path, _Module())

    orphan_index = library / "tskx" / "index" / "g0002.json"
    assert orphan_index.is_file()
    assert manifest.read_manifest(library).games[0].generation == "g0001"

    result = _collect(library, changed_path, report_path, _Module())

    assert result.generation == "g0003"
    assert result.entries[0].key == "Assets/changed.asset"
    assert manifest.read_manifest(library).games[0].generation == "g0003"
    assert verify_generation(library, "tskx", "g0003").ok
