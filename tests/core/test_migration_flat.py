"""旧代际到单棵活树迁移的安全性与幂等性。"""

import hashlib
import json
import os
from pathlib import Path

import pytest

from core.library.manifest import activate, read_manifest
from core.library.migration import apply_flat, plan_flat
from core.library.schema import GenerationIndex, IndexEntry, LibraryFile, SourceRef


def _legacy_library(
    root,
    game="tskx",
    generation="g0003",
    *,
    file_payload=b"asset-data",
    expected_payload=None,
):
    """在临时目录中创建一个旧布局激活代际及可选资产。"""
    generation_root = root / "generations" / game / generation
    generation_root.mkdir(parents=True)
    entries = []
    if file_payload is not None:
        relative = "assets/other/12345678/example.bin"
        source = generation_root / relative
        source.parent.mkdir(parents=True)
        source.write_bytes(file_payload)
        expected = file_payload if expected_payload is None else expected_payload
        entries.append(
            IndexEntry(
                "example",
                "other",
                "example",
                [],
                [LibraryFile(relative, "text", len(expected), hashlib.sha256(expected).hexdigest())],
                [],
                [],
                True,
                {},
            )
        )
    index = GenerationIndex(1, game, generation, SourceRef("v1", "catalog"), entries)
    index_source = generation_root / "index.json"
    index_source.write_text(
        json.dumps(index.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    activate(root, game, generation, index)
    return generation_root, index_source


def _snapshot(root):
    """记录测试库的目录、文件元数据和字节，检测 dry-run 是否写盘。"""
    result = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        stat = path.lstat()
        result.append(
            (
                relative,
                stat.st_mode,
                stat.st_size,
                stat.st_mtime_ns,
                path.read_bytes() if path.is_file() and not path.is_symlink() else None,
            )
        )
    return result


def test_flat_plan_dry_run_does_not_write_to_library(tmp_path):
    """计划生成只读旧索引与源文件，不创建游戏目录或锁文件。"""
    generation_root, _index_source = _legacy_library(tmp_path)
    before = _snapshot(tmp_path)

    plan = plan_flat(tmp_path, "tskx")

    assert plan.files == 2
    assert plan.bytes > 0
    assert _snapshot(tmp_path) == before
    assert generation_root.is_dir()
    assert not (tmp_path / "tskx").exists()


def test_flat_apply_links_tskx_assets_and_moves_all_derived_families(tmp_path):
    """TSKX 的资源、播放目录与稳定派生文档落入同一活树。"""
    generation_root, index_source = _legacy_library(tmp_path)
    for directory in ("story", "view", "viewer-ext", "native-ui"):
        file = generation_root / directory / "sample.json"
        file.parent.mkdir(parents=True)
        file.write_text(directory, encoding="utf-8")
    derived_root = tmp_path / "derived" / "tskx"
    (derived_root / "titleband").mkdir(parents=True)
    for name in ("book.json", "story.json", "summary.md", "coverage.json"):
        (derived_root / name).write_text(name, encoding="utf-8")
    (derived_root / "titleband" / "unit.json").write_text("title", encoding="utf-8")
    source_index_bytes = index_source.read_bytes()
    original_asset = generation_root / "assets" / "other" / "12345678" / "example.bin"
    source_inode = os.stat(original_asset).st_ino

    result = apply_flat(tmp_path, plan_flat(tmp_path, "tskx"))

    game_root = tmp_path / "tskx"
    migrated_asset = game_root / "assets" / "other" / "12345678" / "example.bin"
    assert source_inode == os.stat(migrated_asset).st_ino
    assert (game_root / "index" / "g0003.json").read_bytes() == source_index_bytes
    for directory in ("story", "view", "viewer-ext", "native-ui"):
        assert (game_root / directory / "sample.json").read_text(encoding="utf-8") == directory
    for name in ("book.json", "story.json", "summary.md", "coverage.json"):
        assert (game_root / "derived" / name).is_file()
    assert (game_root / "derived" / "titleband" / "unit.json").read_text() == "title"
    active = read_manifest(tmp_path).games[0]
    assert active.path == "tskx"
    assert active.index == "tskx/index/g0003.json"
    assert active.generation == "g0003"
    assert not (tmp_path / "generations" / "tskx").exists()
    assert result.files == 11


def test_flat_apply_orders_assets_index_derived_verify_commit_and_delete(
    tmp_path, monkeypatch
):
    """先落位资产与索引，再落位派生文件，最后校验、提交并清理旧目录。"""
    import core.library.migration as migration

    generation_root, _index_source = _legacy_library(tmp_path)
    story_file = generation_root / "story" / "story.json"
    story_file.parent.mkdir(parents=True)
    story_file.write_text("{}", encoding="utf-8")
    events = []
    original_link = migration._flat_link_one
    original_copy_index = migration._flat_copy_index
    original_verify = migration._flat_verify
    original_commit = migration.commit
    original_delete = migration._flat_delete

    def record_link(root, source, destination):
        destination_parts = destination.relative_to(root / "tskx").parts
        phase = "asset" if destination_parts[0] == "assets" else "derived"
        events.append(phase)
        return original_link(root, source, destination)

    def record_copy_index(root, source, destination):
        events.append("index")
        return original_copy_index(root, source, destination)

    def record_verify(root, game, generation):
        events.append("verify")
        return original_verify(root, game, generation)

    def record_commit(*args, **kwargs):
        events.append("commit")
        return original_commit(*args, **kwargs)

    def record_delete(plan):
        events.append("delete")
        return original_delete(plan)

    monkeypatch.setattr(migration, "_flat_link_one", record_link)
    monkeypatch.setattr(migration, "_flat_copy_index", record_copy_index)
    monkeypatch.setattr(migration, "_flat_verify", record_verify)
    monkeypatch.setattr(migration, "commit", record_commit)
    monkeypatch.setattr(migration, "_flat_delete", record_delete)

    apply_flat(tmp_path, plan_flat(tmp_path, "tskx"))

    assert events == ["asset", "index", "derived", "verify", "commit", "delete"]


@pytest.mark.parametrize("game", ["dotabyss", "aoharu"])
def test_flat_apply_migrates_versioned_external_derived_for_each_game(tmp_path, game):
    """DOTABYSS 与 Aoharu 的代际派生目录落到各自活树的 derived。"""
    generation_root, _index_source = _legacy_library(
        tmp_path, game, file_payload=None
    )
    old_derived = tmp_path / "derived" / game / "g0003"
    (old_derived / "nested").mkdir(parents=True)
    (old_derived / "nested" / "catalog.json").write_text(game, encoding="utf-8")

    apply_flat(tmp_path, plan_flat(tmp_path, game))

    assert (tmp_path / game / "derived" / "nested" / "catalog.json").read_text() == game
    assert not generation_root.exists()
    assert not old_derived.exists()
    assert read_manifest(tmp_path).games[0].path == game


def test_flat_apply_migrates_plugin_game_not_known_to_core(tmp_path):
    """核心不枚举插件 ID，任意安全且已激活的游戏都可迁移。"""
    generation_root, _index_source = _legacy_library(tmp_path, "example")
    old_derived = tmp_path / "derived" / "example" / "g0003"
    old_derived.mkdir(parents=True)
    (old_derived / "catalog.json").write_text("example", encoding="utf-8")

    result = apply_flat(tmp_path, plan_flat(tmp_path, "example"))

    assert result.game == "example"
    assert (tmp_path / "example" / "derived" / "catalog.json").read_text() == "example"
    assert read_manifest(tmp_path).games[0].path == "example"
    assert not generation_root.exists()
    assert not old_derived.exists()


def test_flat_plan_and_apply_are_idempotent(tmp_path):
    """完成迁移后计划为空，重复 apply 不重建硬链接。"""
    generation_root, _index_source = _legacy_library(tmp_path)
    first = apply_flat(tmp_path, plan_flat(tmp_path, "tskx"))
    asset = tmp_path / "tskx" / "assets" / "other" / "12345678" / "example.bin"
    inode = os.stat(asset).st_ino

    second_plan = plan_flat(tmp_path, "tskx")
    second = apply_flat(tmp_path, second_plan)

    assert first.files == 2
    assert second_plan.links == []
    assert second_plan.files == 0
    assert second.files == 0
    assert os.stat(asset).st_ino == inode
    assert not generation_root.exists()


def test_flat_apply_skips_preexisting_identical_hardlink_target(tmp_path):
    """目标已与源摘要一致时不重复建链，只复制缺失索引。"""
    generation_root, _index_source = _legacy_library(tmp_path)
    source = generation_root / "assets" / "other" / "12345678" / "example.bin"
    destination = tmp_path / "tskx" / "assets" / "other" / "12345678" / "example.bin"
    destination.parent.mkdir(parents=True)
    os.link(source, destination)
    inode = os.stat(destination).st_ino

    plan = plan_flat(tmp_path, "tskx")
    result = apply_flat(tmp_path, plan)

    assert plan.links == []
    assert plan.files == 1
    assert result.files == 1
    assert os.stat(destination).st_ino == inode


def test_flat_apply_aborts_on_same_size_content_conflict_without_deleting_source(tmp_path):
    """执行前出现同大小异内容目标时拒绝覆盖并保留旧代际。"""
    generation_root, _index_source = _legacy_library(tmp_path)
    plan = plan_flat(tmp_path, "tskx")
    destination = tmp_path / "tskx" / "assets" / "other" / "12345678" / "example.bin"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"DIFFERENT!")
    manifest_before = (tmp_path / "manifest.json").read_bytes()

    with pytest.raises(RuntimeError, match="冲突"):
        apply_flat(tmp_path, plan)

    assert generation_root.is_dir()
    assert (generation_root / "assets" / "other" / "12345678" / "example.bin").is_file()
    assert destination.read_bytes() == b"DIFFERENT!"
    assert (tmp_path / "manifest.json").read_bytes() == manifest_before


def test_flat_apply_rejects_a_stale_source_snapshot(tmp_path):
    """计划生成后源文件变化时拒绝继续落位。"""
    generation_root, _index_source = _legacy_library(tmp_path)
    plan = plan_flat(tmp_path, "tskx")
    source = generation_root / "assets" / "other" / "12345678" / "example.bin"
    source.write_bytes(b"altered!!!")

    with pytest.raises(RuntimeError, match="计划已变化"):
        apply_flat(tmp_path, plan)

    assert generation_root.is_dir()
    assert not (tmp_path / "tskx" / "assets").exists()


def test_flat_plan_rejects_an_unreadable_active_index(tmp_path):
    """激活索引损坏时计划失败，不尝试创建活树文件。"""
    generation_root, index_source = _legacy_library(tmp_path)
    index_source.write_bytes(b"not-json")

    with pytest.raises(RuntimeError, match="快速校验失败"):
        plan_flat(tmp_path, "tskx")

    assert generation_root.is_dir()
    assert not (tmp_path / "tskx").exists()


def test_flat_apply_full_verify_failure_keeps_manifest_and_old_generation(tmp_path):
    """新活树全量校验失败时不提交清单，也不删除源目录。"""
    generation_root, _index_source = _legacy_library(
        tmp_path, file_payload=b"bad-bytes", expected_payload=b"good-data"
    )
    manifest_before = (tmp_path / "manifest.json").read_bytes()

    with pytest.raises(RuntimeError, match="SHA-256"):
        apply_flat(tmp_path, plan_flat(tmp_path, "tskx"), verify_full=True)

    assert (tmp_path / "manifest.json").read_bytes() == manifest_before
    assert generation_root.is_dir()
    assert (tmp_path / "generations" / "tskx" / "g0003" / "index.json").is_file()


def test_flat_apply_without_verify_commits_manifest_but_retains_sources(tmp_path):
    """跳过全量校验仍提交活树指针，但保留全部旧目录。"""
    generation_root, _index_source = _legacy_library(
        tmp_path,
        "dotabyss",
        file_payload=b"bad",
        expected_payload=b"dog",
    )
    old_derived = tmp_path / "derived" / "dotabyss" / "g0003"
    old_derived.mkdir(parents=True)
    (old_derived / "catalog.json").write_text("old", encoding="utf-8")

    apply_flat(tmp_path, plan_flat(tmp_path, "dotabyss"), verify_full=False)

    assert read_manifest(tmp_path).games[0].path == "dotabyss"
    assert generation_root.is_dir()
    assert old_derived.is_dir()


def test_flat_apply_reports_old_directory_deletion_failure(tmp_path, monkeypatch):
    """清单提交后旧目录删除失败时抛错并指出未删目录。"""
    import core.library.migration as migration

    generation_root, _index_source = _legacy_library(tmp_path)
    original_rmtree = migration.shutil.rmtree

    def fail_generation_delete(path, *args, **kwargs):
        if Path(path) == generation_root.parent:
            raise PermissionError("test lock")
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(migration.shutil, "rmtree", fail_generation_delete)

    with pytest.raises(RuntimeError, match="未删除项"):
        apply_flat(tmp_path, plan_flat(tmp_path, "tskx"))

    assert read_manifest(tmp_path).games[0].path == "tskx"
    assert generation_root.is_dir()


def test_flat_plan_rejects_missing_or_unsafe_activation(tmp_path):
    """缺失激活项与路径穿越游戏 ID 都 fail closed。"""
    with pytest.raises(RuntimeError, match="激活"):
        plan_flat(tmp_path, "tskx")
    with pytest.raises(ValueError):
        plan_flat(tmp_path, "../outside")
    with pytest.raises(ValueError):
        plan_flat(tmp_path, "example/extra")
