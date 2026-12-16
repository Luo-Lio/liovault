"""选择性删除任务的向导校验、代际发布与事务收尾。"""

import json
import threading
from types import SimpleNamespace

import pytest

from collector.pipeline.delete import _dependency_closure, delete_selected
from collector.tasks import TaskManager, TaskState
from collector.wizard import validate_payload
from core.library.manifest import read_manifest
from core.library.schema import GenerationIndex, IndexEntry, SourceRef
from core.library.verify import verify_generation
from core.library.writer import GenerationWriter
from tests.helpers import wait_until

GAME = "fake-game"
_BASE_KEYS = ("char-alice", "story-alice-1", "char-bob", "story-bob-1", "shared-art")


def _json_bytes(document: dict) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _derived_document(index: GenerationIndex, characters: list[dict]) -> dict:
    return {
        "schema": index.schema,
        "game": index.game,
        "generation": index.generation,
        "source": index.source.to_dict(),
        "source_mode": "official_cdn",
        "characters": characters,
    }


def _make_library(root) -> dict:
    writer = GenerationWriter(root, GAME, "g0001")
    entries = []
    for key in _BASE_KEYS:
        file = writer.add_file("other", "text", f"{key}.txt", key.encode("utf-8"))
        dependencies = ["shared-art"] if key.startswith("story-") else []
        entries.append(IndexEntry(
            key=key,
            kind="other",
            group=key,
            tags=[],
            files=[file],
            source_bundles=[],
            depends_on=dependencies,
            complete=True,
            ext={},
        ))
    old_index = writer.write_index(SourceRef("v1", "test-catalog"), entries)
    writer.stage_derived(
        "derived/catalog.json",
        _json_bytes(_derived_document(old_index, [{"id": "alice"}, {"id": "bob"}])),
    )
    writer.stage_derived("derived/stories/alice.json", _json_bytes({"id": "alice"}))
    writer.stage_derived("derived/stories/bob.json", _json_bytes({"id": "bob"}))
    writer.stage_derived("derived/unused.json", b"obsolete document")
    writer.commit(old_index)
    writer.materialize_derived()

    overlay = {
        "schema": 1,
        "game": GAME,
        "generation": "g0001",
        "entries": [{"key": key} for key in (
            "char-alice", "story-alice-1", "char-bob", "story-bob-1",
        )],
        "catalog": {
            "stories": [
                {"key": "story-alice-1", "path": "stories/alice.json"},
                {"key": "story-bob-1", "path": "stories/bob.json"},
            ],
        },
    }
    overlay_path = root / GAME / "derived" / "view" / "overlay.json"
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    overlay_path.write_bytes(_json_bytes(overlay))
    return {
        "index": old_index,
        "index_bytes": (root / GAME / "index" / "g0001.json").read_bytes(),
        "assets": {
            item.path: (root / GAME / item.path).read_bytes()
            for entry in old_index.entries
            for item in entry.files
        },
        "overlay": overlay,
    }


def _make_module(*, planner=None, filter_error=None, filter_gate=None):
    calls: dict[str, list] = {
        "validate": [],
        "plan": [],
        "build": [],
        "artifacts": [],
        "overlay": [],
    }

    def validate_delete_selection(characters, stories):
        calls["validate"].append((list(characters), list(stories)))

    def plan_delete(characters, stories, index, catalog, overlay):
        calls["plan"].append({
            "characters": list(characters),
            "stories": list(stories),
            "index": index,
            "catalog": catalog,
            "overlay": overlay,
        })
        if planner is not None:
            return planner(characters, stories, index, catalog, overlay)
        if characters:
            keys = ["char-alice", "story-alice-1"]
            story_keys = ["story-alice-1"]
            character_ids = list(characters)
            art_ids = ["art-alice"]
        else:
            keys = list(stories)
            story_keys = list(stories)
            character_ids = []
            art_ids = []
        return {
            "keys": keys,
            "story_keys": story_keys,
            "character_ids": character_ids,
            "art_ids": art_ids,
        }

    def build_derived(index, generation_root, *, partial=False):
        calls["build"].append((index, generation_root, partial))
        document = _derived_document(index, [{"id": "alice"}, {"id": "bob"}])
        return {"catalog.json": _json_bytes(document)}

    def filter_delete_artifacts(payloads, plan):
        calls["artifacts"].append((dict(payloads), dict(plan)))
        if filter_gate is not None:
            filter_gate[0].set()
            if not filter_gate[1].wait(5):
                raise TimeoutError("test did not release artifact filter")
        if filter_error is not None:
            raise filter_error
        document = json.loads(payloads["catalog.json"].decode("utf-8"))
        deleted_characters = set(plan["character_ids"])
        document["characters"] = [
            row for row in document["characters"]
            if row.get("id") not in deleted_characters
        ]
        document["deleted"] = {
            "keys": list(plan["keys"]),
            "story_keys": list(plan["story_keys"]),
            "art_ids": list(plan["art_ids"]),
        }
        return {"catalog.json": _json_bytes(document)}

    def filter_delete_overlay(document, plan):
        calls["overlay"].append((document, dict(plan)))
        removed = set(plan["keys"])
        result = dict(document)
        result["entries"] = [
            row for row in document["entries"] if row.get("key") not in removed
        ]
        catalog = dict(document.get("catalog") or {})
        catalog["stories"] = [
            row for row in catalog.get("stories", [])
            if row.get("key") not in set(plan["story_keys"])
        ]
        result["catalog"] = catalog
        return result

    module = SimpleNamespace(
        validate_delete_selection=validate_delete_selection,
        plan_delete=plan_delete,
        build_derived=build_derived,
        filter_delete_artifacts=filter_delete_artifacts,
        filter_delete_overlay=filter_delete_overlay,
        expand_story_selection=lambda stories, *_args, **_kwargs: list(stories),
        calls=calls,
    )
    return module


def _delete(root, module, characters=None, stories=None, *, prune_keep=0, **kwargs):
    return delete_selected(
        root,
        GAME,
        module,
        list(characters or []),
        list(stories or []),
        prune_keep=prune_keep,
        **kwargs,
    )


def _active_index(root) -> GenerationIndex:
    row = read_manifest(root).games[0]
    return GenerationIndex.from_dict(
        json.loads((root / row.index).read_text(encoding="utf-8"))
    )


def _valid_payload(**extra) -> dict:
    return {
        "game": GAME,
        "action": "delete",
        "delete_characters": ["alice"],
        **extra,
    }


def test_validate_payload_accepts_delete_selection():
    module = _make_module()

    payload = validate_payload(
        _valid_payload(delete_stories=["story-alice-1"]),
        {GAME},
        module_resolver=lambda _game: module,
    )

    assert payload == {
        "game": GAME,
        "action": "delete",
        "delete_characters": ["alice"],
        "delete_stories": ["story-alice-1"],
    }
    assert module.calls["validate"] == [(["alice"], ["story-alice-1"])]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (_valid_payload(selection=["alice"]), "action=delete 不接受这些字段"),
        ({"game": GAME, "action": "delete"}, "至少需要一个角色或剧情键"),
        (_valid_payload(delete_characters=["alice", 7]), "非空字符串"),
    ],
)
def test_validate_payload_rejects_invalid_delete_selection(payload, message):
    with pytest.raises(ValueError, match=message):
        validate_payload(payload, {GAME}, module_resolver=lambda _game: _make_module())


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ("validate_delete_selection", "不支持资源删除"),
        ("plan_delete", "未提供资源删除选择器"),
        ("build_derived", "删除所需能力: build_derived"),
        ("filter_delete_artifacts", "删除所需能力: filter_delete_artifacts"),
        ("filter_delete_overlay", "删除所需能力: filter_delete_overlay"),
    ],
)
def test_validate_payload_rejects_missing_delete_capability(missing, message):
    module = _make_module()
    delattr(module, missing)

    with pytest.raises(ValueError, match=message):
        validate_payload(_valid_payload(), {GAME}, module_resolver=lambda _game: module)


def test_delete_characters_publishes_filtered_generation(tmp_path):
    before = _make_library(tmp_path)
    module = _make_module()

    generation = _delete(tmp_path, module, characters=["alice"])

    assert generation == "g0002"
    manifest_row = read_manifest(tmp_path).games[0]
    assert (manifest_row.generation, manifest_row.index) == (
        "g0002", f"{GAME}/index/g0002.json",
    )
    assert {entry.key for entry in _active_index(tmp_path).entries} == {
        "char-bob", "story-bob-1", "shared-art",
    }
    assert (tmp_path / GAME / "index" / "g0001.json").read_bytes() == before["index_bytes"]
    assert {
        path: (tmp_path / GAME / path).read_bytes() for path in before["assets"]
    } == before["assets"]
    assert verify_generation(tmp_path, GAME, "g0001").ok

    catalog = json.loads(
        (tmp_path / GAME / "derived" / "catalog.json").read_text(encoding="utf-8")
    )
    assert [row["id"] for row in catalog["characters"]] == ["bob"]
    assert catalog["deleted"] == {
        "keys": ["char-alice", "story-alice-1"],
        "story_keys": ["story-alice-1"],
        "art_ids": ["art-alice"],
    }

    overlay_path = tmp_path / GAME / "derived" / "view" / "overlay.json"
    overlay = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert overlay["generation"] == "g0002"
    assert {row["key"] for row in overlay["entries"]} == {
        "char-bob", "story-bob-1",
    }
    assert [row["key"] for row in overlay["catalog"]["stories"]] == ["story-bob-1"]
    assert (tmp_path / GAME / "derived" / "stories" / "bob.json").is_file()
    assert not (tmp_path / GAME / "derived" / "stories" / "alice.json").exists()
    assert not (tmp_path / GAME / "derived" / "unused.json").exists()
    assert not (tmp_path / GAME / ".next").exists()


def test_delete_prefers_module_specific_rebuild(tmp_path):
    """插件提供删除专用重建时优先使用，不再走整代 build_derived。"""
    _make_library(tmp_path)
    module = _make_module()
    calls = module.calls
    calls["rebuild_delete"] = []

    def rebuild_for_delete(index, generation_root):
        calls["rebuild_delete"].append((index, generation_root))
        document = _derived_document(index, [{"id": "alice"}, {"id": "bob"}])
        return {"catalog.json": _json_bytes(document)}

    module.build_derived_for_delete = rebuild_for_delete

    generation = _delete(tmp_path, module, characters=["alice"])

    assert generation == "g0002"
    assert len(calls["rebuild_delete"]) == 1
    assert calls["build"] == []


def test_delete_accepts_plugin_without_derived_identity(tmp_path):
    """未声明 require_derived_identity 的插件（如 TSKX）派生文档不必带身份字段。"""
    _make_library(tmp_path)
    module = _make_module()

    def build_derived(index, generation_root, *, partial=False):
        return {"book.json": _json_bytes({"schema": 1, "source": {}, "units": []})}

    def filter_delete_artifacts(payloads, plan):
        return dict(payloads)

    module.build_derived = build_derived
    module.filter_delete_artifacts = filter_delete_artifacts

    generation = _delete(tmp_path, module, characters=["alice"])

    assert generation == "g0002"
    book = json.loads(
        (tmp_path / GAME / "derived" / "book.json").read_text(encoding="utf-8")
    )
    assert book == {"schema": 1, "source": {}, "units": []}
    assert read_manifest(tmp_path).games[0].generation == "g0002"


def test_delete_requires_identity_when_plugin_declares_it(tmp_path):
    """声明 require_derived_identity 的插件仍拒绝缺身份的派生文档。"""
    _make_library(tmp_path)
    module = _make_module()
    module.require_derived_identity = True

    def build_derived(index, generation_root, *, partial=False):
        return {"book.json": _json_bytes({"schema": 1, "source": {}})}

    module.build_derived = build_derived

    with pytest.raises(ValueError, match="派生 JSON 身份与候选 generation 不匹配"):
        _delete(tmp_path, module, characters=["alice"])
    assert read_manifest(tmp_path).games[0].generation == "g0001"


def test_delete_story_preserves_story_keys_plan_semantics(tmp_path):
    _make_library(tmp_path)
    module = _make_module()

    _delete(tmp_path, module, stories=["story-alice-1"])

    plan_call = module.calls["plan"][0]
    assert plan_call["characters"] == []
    assert plan_call["stories"] == ["story-alice-1"]
    expected_plan = {
        "keys": ["story-alice-1"],
        "story_keys": ["story-alice-1"],
        "character_ids": [],
        "art_ids": [],
    }
    assert module.calls["artifacts"][0][1] == expected_plan
    assert module.calls["overlay"][0][1] == expected_plan
    assert {entry.key for entry in _active_index(tmp_path).entries} == {
        "char-alice", "char-bob", "story-bob-1", "shared-art",
    }
    assert read_manifest(tmp_path).games[0].generation == "g0002"


def test_delete_plan_filters_overlay_only_keys(tmp_path):
    """计划中的 overlay-only 资源不在基础索引，仍须传入插件过滤器。"""
    before = _make_library(tmp_path)
    overlay = before["overlay"]
    overlay["entries"].append({"key": "overlay-only"})
    overlay_path = tmp_path / GAME / "derived" / "view" / "overlay.json"
    overlay_path.write_bytes(_json_bytes(overlay))
    module = _make_module(
        planner=lambda *_args: {
            "keys": ["overlay-only"], "story_keys": ["story-alice-1"],
            "character_ids": [], "art_ids": [],
        }
    )

    _delete(tmp_path, module, stories=["story-alice-1"])

    assert module.calls["overlay"][0][1]["keys"] == ["overlay-only"]
    actual = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert "overlay-only" not in {row["key"] for row in actual["entries"]}


def test_delete_reclaims_removed_overlay_assets_and_keeps_surviving_ones(tmp_path):
    """删除 overlay 条目时回收其资产，同时保留仍被 overlay 引用的文件。"""
    before = _make_library(tmp_path)
    overlay = before["overlay"]
    removed_path = tmp_path / GAME / "assets" / "other" / "overlay-alice.bin"
    kept_path = tmp_path / GAME / "assets" / "other" / "overlay-bob.bin"
    removed_path.write_bytes(b"removed overlay payload")
    kept_path.write_bytes(b"surviving overlay payload")
    overlay["entries"].extend([
        {
            "key": "overlay-alice",
            "files": [{"role": "text", "path": "assets/other/overlay-alice.bin"}],
        },
        {
            "key": "overlay-bob",
            "files": [{"role": "text", "path": "assets/other/overlay-bob.bin"}],
        },
    ])
    (tmp_path / GAME / "derived" / "view" / "overlay.json").write_bytes(
        _json_bytes(overlay)
    )
    module = _make_module(
        planner=lambda *_args: {
            "keys": ["overlay-alice"], "story_keys": [],
            "character_ids": [], "art_ids": [],
        }
    )

    _delete(tmp_path, module, characters=["alice"], prune_keep=3)

    assert not removed_path.exists()
    assert kept_path.read_bytes() == b"surviving overlay payload"
    assert all(
        (tmp_path / GAME / path).is_file() for path in before["assets"]
    )


def test_dependency_closure_preserves_shared_dependency_until_last_dependent_is_removed():
    """共享依赖只在全部依赖者被删时才进入删除闭包。"""
    source = SourceRef("v1", "test-catalog")
    index = GenerationIndex(1, GAME, "g0001", source, [
        IndexEntry("selected", "other", "g", [], [], [], ["shared"], True, {}),
        IndexEntry("survivor", "other", "g", [], [], [], ["shared"], True, {}),
        IndexEntry("shared", "other", "g", [], [], [], [], True, {}),
        IndexEntry("owned", "other", "g", [], [], [], ["selected"], True, {}),
    ])

    assert _dependency_closure(index, {"selected"}) == {"selected", "owned"}
    assert _dependency_closure(index, {"selected", "survivor"}) == {
        "selected", "survivor", "shared", "owned",
    }


def test_make_runner_dispatches_delete_payload(monkeypatch, tmp_path):
    """runner 将删除 payload 与协作式回调交给删除流水线。"""
    from collector import wizard
    from collector.pipeline import delete as delete_module

    module = SimpleNamespace()
    monkeypatch.setattr(wizard, "_load_game_modules", lambda *_args: {GAME: module})
    calls = []

    def delete_runner(library_root, game, entry, characters, stories, **kwargs):
        calls.append((library_root, game, entry, characters, stories, kwargs))
        return "g0002"

    monkeypatch.setattr(delete_module, "delete_selected", delete_runner)
    runner = wizard.make_runner(library_root=tmp_path, games_root=tmp_path)
    on_progress = object()
    should_cancel = object()

    result = runner({
        "game": GAME, "action": "delete", "delete_characters": ["alice"],
        "delete_stories": ["story-1"],
    }, on_progress, should_cancel)

    assert result == "g0002"
    assert calls == [(
        tmp_path, GAME, module, ["alice"], ["story-1"],
        {"on_progress": on_progress, "should_cancel": should_cancel, "prune_keep": 3},
    )]


@pytest.mark.parametrize(
    ("planned", "message"),
    [
        ({"keys": ["not-in-active-index"]}, "活动索引中不存在的 key"),
        ({"keys": "char-alice"}, "字段 keys 必须是字符串集合"),
        ({"keys": [], "story_keys": [], "character_ids": [], "art_ids": []}, "没有选择任何角色"),
    ],
)
def test_delete_rejects_invalid_or_empty_plan(tmp_path, planned, message):
    _make_library(tmp_path)
    module = _make_module(planner=lambda *_args: planned)

    with pytest.raises(ValueError, match=message):
        _delete(tmp_path, module, characters=["alice"])

    assert read_manifest(tmp_path).games[0].generation == "g0001"
    assert not (tmp_path / GAME / ".next").exists()


def test_artifact_filter_failure_aborts_staging_without_changing_active_generation(tmp_path):
    before = _make_library(tmp_path)
    module = _make_module(filter_error=RuntimeError("artifact filter failed"))

    with pytest.raises(RuntimeError, match="artifact filter failed"):
        _delete(tmp_path, module, characters=["alice"])

    assert read_manifest(tmp_path).games[0].generation == "g0001"
    assert (tmp_path / GAME / "index" / "g0001.json").read_bytes() == before["index_bytes"]
    assert {
        path: (tmp_path / GAME / path).read_bytes() for path in before["assets"]
    } == before["assets"]
    assert (tmp_path / GAME / "derived" / "view" / "overlay.json").read_bytes() == _json_bytes(
        before["overlay"]
    )
    assert not (tmp_path / GAME / ".next").exists()
    assert not list((tmp_path / GAME).rglob("*.part"))
    assert verify_generation(tmp_path, GAME, "g0001").ok


def test_task_cancellation_during_filter_finishes_cancelled_without_publication(tmp_path):
    before = _make_library(tmp_path)
    filtering, release_filter = threading.Event(), threading.Event()
    module = _make_module(filter_gate=(filtering, release_filter))

    def runner(payload, on_progress, should_cancel):
        return delete_selected(
            tmp_path,
            GAME,
            module,
            payload["delete_characters"],
            payload["delete_stories"],
            on_progress=on_progress,
            should_cancel=should_cancel,
            prune_keep=0,
        )

    manager = TaskManager(runner)
    task_id = manager.start({
        "game": GAME,
        "delete_characters": ["alice"],
        "delete_stories": [],
    })
    try:
        assert filtering.wait(5)
        assert (tmp_path / GAME / ".next").is_dir()
        assert manager.cancel(task_id) is True
    finally:
        release_filter.set()

    wait_until(lambda: manager.get(task_id).state is TaskState.CANCELLED)
    record = manager.get(task_id)
    assert record.ended_at is not None
    assert record.generation is None
    assert read_manifest(tmp_path).games[0].generation == "g0001"
    assert (tmp_path / GAME / "index" / "g0001.json").read_bytes() == before["index_bytes"]
    assert not (tmp_path / GAME / ".next").exists()
    assert verify_generation(tmp_path, GAME, "g0001").ok

