"""旧库迁移命令的 dry-run、显式执行和稳定输出。"""

import json

from collector.cli import main
from core.library.manifest import activate, read_manifest
from core.library.schema import GenerationIndex, SourceRef


def _legacy_library(root):
    """在临时目录中建立带旧派生布局的库。"""
    generation_root = root / "generations" / "tskx" / "g0002"
    generation_root.mkdir(parents=True)
    (generation_root / "index.json").write_text(
        json.dumps({
            "schema": 1,
            "game": "tskx",
            "generation": "g0002",
            "source": {"asset_version": "v2", "catalog_hash": "hash"},
            "entries": [],
        }),
        encoding="utf-8",
    )
    activate(root, "tskx", "g0002", GenerationIndex(1, "tskx", "g0002", SourceRef("v2", "hash"), []))
    legacy = root / "derived" / "tskx" / "view" / "g0002"
    legacy.mkdir(parents=True)
    (legacy / "index.json").write_text('{"source_generation":"g0002"}', encoding="utf-8")
    return legacy


def test_migrate_library_cli_defaults_to_dry_run(tmp_path, capsys):
    """未传 --apply 时只报告工作量，不改旧目录。"""
    source = _legacy_library(tmp_path)

    assert main(["migrate-library", "--library-root", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "dry-run" in output
    assert "g0002" not in output
    assert source.is_dir()
    assert not (tmp_path / "generations" / "tskx" / "g0002" / "derived" / "view").exists()


def test_migrate_library_cli_requires_explicit_apply_to_move(tmp_path, capsys):
    """只有 --apply 才将旧派生目录迁入版本目录。"""
    source = _legacy_library(tmp_path)

    assert main(["migrate-library", "--library-root", str(tmp_path), "--apply"]) == 0

    output = capsys.readouterr().out
    assert "已迁移" in output
    assert "g0002" not in output
    assert not source.exists()
    assert (tmp_path / "generations" / "tskx" / "g0002" / "derived" / "view" / "index.json").is_file()


def test_migrate_library_cli_to_flat_defaults_to_dry_run(tmp_path, capsys):
    """--to-flat 默认只输出活树计划，不修改旧代际。"""
    source = _legacy_library(tmp_path)

    assert main([
        "migrate-library", "--to-flat", "--library-root", str(tmp_path),
        "--game", "tskx",
    ]) == 0

    output = capsys.readouterr().out
    assert "dry-run" in output
    assert source.is_dir()
    assert not (tmp_path / "tskx").exists()


def test_migrate_library_cli_to_flat_apply_migrates_selected_game(tmp_path, capsys):
    """--to-flat --apply 执行活树迁移并更新清单。"""
    source = _legacy_library(tmp_path)

    assert main([
        "migrate-library", "--to-flat", "--library-root", str(tmp_path),
        "--game", "tskx", "--apply",
    ]) == 0

    output = capsys.readouterr().out
    assert "单棵活树" in output
    assert not source.exists()
    active = read_manifest(tmp_path).games[0]
    assert active.path == "tskx"
    assert active.index == "tskx/index/g0002.json"


def test_migrate_library_cli_rejects_empty_game_instead_of_using_default(tmp_path, capsys):
    """显式空游戏 ID 必须失败，不能被当成默认 tskx 并执行迁移。"""
    source = _legacy_library(tmp_path)

    assert main([
        "migrate-library", "--to-flat", "--library-root", str(tmp_path),
        "--game", "", "--apply",
    ]) == 1

    assert capsys.readouterr().err
    assert source.is_dir()
    assert read_manifest(tmp_path).games[0].path == "generations/tskx/g0002"


def test_migrate_library_cli_to_flat_uses_default_root_without_creating_it(
    tmp_path, monkeypatch, capsys
):
    """未指定库根时读取默认路径，dry-run 不创建额外目录。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "dmm-story-vault" / "library-root"
    root.mkdir(parents=True)
    source = _legacy_library(root)

    assert main(["migrate-library", "--to-flat", "--game", "tskx"]) == 0

    assert "dry-run" in capsys.readouterr().out
    assert source.is_dir()
    assert not (root / ".locks").exists()
