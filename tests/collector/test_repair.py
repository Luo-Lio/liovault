"""通用派生文档身份修复任务。"""

import json

import pytest

from collector.pipeline.errors import Cancelled
from collector.pipeline.repair import repair_derived_identity
from core.library.schema import SourceRef
from core.library.writer import GenerationWriter

GAME = "repair-game"


def _json_bytes(document: dict) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _make_library(root, derived_documents: dict[str, bytes] | None = None) -> None:
    writer = GenerationWriter(root, GAME, "g0007")
    source = SourceRef("asset-7", "catalog-hash-7")
    index = writer.write_index(source, [])
    for relative, payload in (derived_documents or {}).items():
        writer.stage_derived(f"derived/{relative}", payload)
    writer.commit(index)
    writer.materialize_derived()


def _identity_document(source: dict, *, game=GAME, generation="g0007") -> dict:
    return {
        "game": game,
        "generation": generation,
        "source": source,
        "source_asset_version": source["asset_version"],
        "source_mode": "official_cdn",
    }


def test_repair_reidentifies_only_stale_source_documents_and_counts_parse_failures(tmp_path):
    active_source = SourceRef("asset-7", "catalog-hash-7").to_dict()
    old_document = _identity_document(
        {"asset_version": "asset-6", "catalog_hash": "catalog-hash-6"},
        game="old-game",
        generation="g0006",
    )
    old_document["source_asset_version"] = "asset-6"
    old_document["source_mode"] = ["invalid"]
    current_bytes = _json_bytes(_identity_document(active_source))
    non_object_source_bytes = _json_bytes({"source": "business-field", "generation": "g0006"})
    _make_library(tmp_path, {
        "current.json": current_bytes,
        "nested/old.json": _json_bytes(old_document),
        "nested/non-object-source.json": non_object_source_bytes,
        "nested/broken.json": b"{not-json",
    })

    progress = []
    generation = repair_derived_identity(tmp_path, GAME, on_progress=progress.append)

    game_root = tmp_path / GAME / "derived"
    assert generation == "g0007"
    assert json.loads((game_root / "nested" / "old.json").read_text(encoding="utf-8")) == {
        **old_document,
        "game": GAME,
        "generation": "g0007",
        "source": active_source,
        "source_asset_version": "asset-7",
        "source_mode": "official_cdn",
    }
    assert (game_root / "current.json").read_bytes() == current_bytes
    assert (game_root / "nested" / "non-object-source.json").read_bytes() == non_object_source_bytes
    assert (game_root / "nested" / "broken.json").read_bytes() == b"{not-json"
    assert progress[-1].phase == "merge"
    assert "改写 1 个" in progress[-1].message
    assert "跳过解析失败 1 个 JSON" in progress[-1].message


def test_repair_cancellation_stops_at_checkpoint(tmp_path, monkeypatch):
    from collector.pipeline import repair as repair_module

    old_source = {"asset_version": "asset-6", "catalog_hash": "catalog-hash-6"}
    old_bytes = _json_bytes(_identity_document(old_source, generation="g0006"))
    _make_library(tmp_path, {"a-old.json": old_bytes, "b-old.json": old_bytes})
    monkeypatch.setattr(repair_module, "_CANCEL_CHECK_INTERVAL", 1)
    checks = 0

    def cancel_after_one_document():
        nonlocal checks
        checks += 1
        return checks > 1

    with pytest.raises(Cancelled, match="取消派生文档身份修复"):
        repair_derived_identity(
            tmp_path, GAME, should_cancel=cancel_after_one_document
        )

    derived = tmp_path / GAME / "derived"
    assert json.loads((derived / "a-old.json").read_text(encoding="utf-8"))["generation"] == "g0007"
    assert (derived / "b-old.json").read_bytes() == old_bytes


def test_repair_without_active_generation_fails(tmp_path):
    with pytest.raises(ValueError, match="没有已激活的游戏代际"):
        repair_derived_identity(tmp_path, GAME)


def test_runner_dispatches_repair_without_loading_game_plugin(monkeypatch, tmp_path):
    from collector import wizard
    from collector.pipeline import repair as repair_module

    calls = []

    def fail_module_load(*_args, **_kwargs):
        raise AssertionError("repair must not load a game plugin")

    def repair_runner(library_root, game, **kwargs):
        calls.append((library_root, game, kwargs))
        return "g0007"

    monkeypatch.setattr(wizard, "_load_game_modules", fail_module_load)
    monkeypatch.setattr(repair_module, "repair_derived_identity", repair_runner)
    on_progress = object()
    should_cancel = object()
    runner = wizard.make_runner(library_root=tmp_path, games_root=tmp_path)

    assert runner(
        {"game": GAME, "action": "repair"}, on_progress, should_cancel
    ) == "g0007"
    assert calls == [(
        tmp_path,
        GAME,
        {"on_progress": on_progress, "should_cancel": should_cancel},
    )]
