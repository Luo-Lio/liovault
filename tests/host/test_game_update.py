"""游戏更新与索引回滚服务用例。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.game_update_contract import UpdateMode, base_item
from core.library import manifest, schema
from host import game_update


def _write_game(games_root: Path, game: str, name: str) -> None:
    """建立 registry 可读取的最小游戏配置。"""
    game_dir = games_root / game
    game_dir.mkdir(parents=True, exist_ok=True)
    (game_dir / "game.json").write_text(
        json.dumps({"schema": 1, "name": name}, ensure_ascii=False),
        encoding="utf-8",
    )


def _write_index(
    library_root: Path,
    game: str,
    generation: str,
    version: str,
    *,
    entry_count: int = 1,
    layout: str = "new",
) -> Path:
    """写入符合 GenerationIndex 契约的最小索引文件。"""
    entries = [
        schema.IndexEntry(
            key=f"key-{generation}-{position}",
            kind="bg",
            group="group",
            tags=[],
            files=[],
            source_bundles=[],
            depends_on=[],
            complete=False,
            ext={},
        )
        for position in range(entry_count)
    ]
    index = schema.GenerationIndex(
        schema.SCHEMA,
        game,
        generation,
        schema.SourceRef(version, f"catalog-{generation}"),
        entries,
    )
    if layout == "new":
        path = library_root / game / "index" / f"{generation}.json"
    else:
        path = library_root / "generations" / game / generation / "index.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(index.to_dict()), encoding="utf-8")
    return path


def _install_pointer(
    library_root: Path,
    game: str,
    generation: str,
    version: str,
    *,
    layout: str = "new",
    metadata: bool = False,
) -> None:
    """让 manifest 指向一份已写入的索引。"""
    path = _write_index(library_root, game, generation, version, layout=layout)
    relative = (
        f"{game}/index/{generation}.json"
        if layout == "new"
        else f"generations/{game}/{generation}"
    )
    pointer = schema.ManifestGame(
        game,
        generation,
        game if layout == "new" else relative,
        version,
        1,
        False,
        f"{game}/index/{generation}.json" if layout == "new" else "",
        metadata,
    )
    current_manifest = manifest.read_manifest(library_root)
    manifest_games = list(current_manifest.games if current_manifest else [])
    manifest_games = [entry for entry in manifest_games if entry.id != game]
    manifest_games.append(pointer)
    manifest.write_manifest_atomic(
        library_root,
        schema.Manifest(
            schema.SCHEMA,
            "0.0.1",
            "2026-11-13T00:00:00Z",
            manifest_games,
        ),
    )
    assert path.is_file()


class _Tasks:
    """只记录 payload，不启动后台线程的任务队列替身。"""

    def __init__(self, records=()):
        self.records = list(records)
        self.started: list[dict] = []

    def list(self):
        return list(self.records)

    def start(self, payload):
        self.started.append(payload)
        return "task-update-1"


class _RecordTasks:
    """记录 payload 与 background 标记的任务队列替身。"""

    def __init__(self):
        self.started: list[tuple[dict, bool]] = []

    def list(self):
        return []

    def start(self, payload, *, background=False):
        self.started.append((payload, background))
        return "task-light-1"


class _StubProvider:
    """固定返回 available 的更新 provider 替身。"""

    modes = (
        UpdateMode(id="light", label="基础资料", description="刷新总览"),
        UpdateMode(id="full", label="完整资源", description="全量更新"),
    )
    uses_manifest = True
    manifest_rules_version = 1

    def __init__(self):
        self.light_payload = {"prefixes": ["Assets/AssetBundles/Sprites/Chara/"]}

    def check(self, ctx):
        return base_item(
            ctx.game, ctx.name, True, "available", ctx.checked_at,
            current_version="v1", latest_version="v2",
            title="有更新", applyable=True,
        )


def _center(tmp_path, games, *, installed=None, tasks=None, metadata=False, **kwargs):
    games_root = tmp_path / "games"
    games_root.mkdir(exist_ok=True)
    for game, name in games.items():
        _write_game(games_root, game, name)
    update_games = {
        "tskx": "games.tskx.update_provider:PROVIDER",
        "aoharu": "games.aoharu.update_provider:PROVIDER",
        "dotabyss": "games.dotabyss.update_provider:PROVIDER",
    }
    index_entries = []
    for game in games:
        entry = {"id": game, "entry": f"games.{game}.module:MODULE"}
        update_entry = update_games.get(game)
        if update_entry is not None:
            entry["update"] = update_entry
        index_entries.append(entry)
    (games_root / "index.json").write_text(
        json.dumps({"schema": 1, "games": index_entries}, ensure_ascii=False),
        encoding="utf-8",
    )
    library_root = tmp_path / "library"
    library_root.mkdir(exist_ok=True)
    if installed:
        for game, (generation, version) in installed.items():
            _install_pointer(
                library_root, game, generation, version, metadata=metadata
            )
    center = game_update.GameUpdateCenter(
        library_root=library_root,
        games_root=games_root,
        tasks=tasks if tasks is not None else _Tasks(),
        **kwargs,
    )
    return center, library_root, games_root




def test_check_rejects_game_without_checker(tmp_path):
    center, _, _ = _center(
        tmp_path,
        {"other-game": "其它游戏"},
        installed={"other-game": ("g0001", "version-1")},
    )

    item = center.check(force=True)["games"][0]

    assert item["state"] == "unsupported"
    assert item["reason"] == "该游戏暂不支持通用更新"


def _stub_metadata_center(tmp_path, monkeypatch, *, tasks=None):
    """装好只有目录快照的 tskx 与替身 provider/清单版本读取，返回更新中心。"""
    monkeypatch.setattr(
        game_update, "load_update_providers",
        lambda *a, **k: {"tskx": _StubProvider()},
    )
    monkeypatch.setattr(
        game_update.update_checks, "_download_manifest_version", lambda game: ""
    )
    monkeypatch.setattr(
        game_update.update_checks, "_download_manifest_rules_version",
        lambda game: None,
    )
    center, _, _ = _center(
        tmp_path,
        {"tskx": "星骑士"},
        installed={"tskx": ("g0001", "v1")},
        metadata=True,
        tasks=tasks if tasks is not None else _RecordTasks(),
    )
    return center


def test_check_metadata_snapshot_checks_official_version(tmp_path, monkeypatch):
    """只有快照时仍检查官方版本；installed 保持 False，清单入口照常给出。"""
    center = _stub_metadata_center(tmp_path, monkeypatch)

    item = center.check(force=True)["games"][0]

    assert item["state"] == "available"
    assert item["applyable"] is True
    assert item["installed"] is False
    assert item["manifestStale"] is True
    assert item["canRefreshManifest"] is True
    assert item["rollbackAvailable"] is False


def test_apply_light_allowed_on_metadata_snapshot(tmp_path, monkeypatch):
    """快照状态可直接跑基础资料更新，不再要求先下载完整资源。"""
    tasks = _RecordTasks()
    center = _stub_metadata_center(tmp_path, monkeypatch, tasks=tasks)

    task_id = center.apply("tskx", "light")

    assert task_id == "task-light-1"
    payload, background = tasks.started[0]
    assert payload["action"] == "update"
    assert payload["update_mode"] == "light"
    assert "Assets/AssetBundles/Sprites/Chara/" in payload.get("prefixes", ())
    assert background is False


def test_background_check_starts_light_on_metadata_snapshot(tmp_path, monkeypatch):
    """快照落后官方时，后台检查自动启动基础资料更新把新内容刷进总览。"""
    tasks = _RecordTasks()
    center = _stub_metadata_center(tmp_path, monkeypatch, tasks=tasks)

    center._background_check()

    assert len(tasks.started) == 1
    payload, background = tasks.started[0]
    assert payload["update_mode"] == "light"
    assert background is True
    assert center._background_state["started"][0]["reason"] == "version"


def test_background_check_starts_light_for_stale_manifest(tmp_path, monkeypatch):
    """清单投影陈旧但版本已是最新时，后台也要自动跑一次基础资料。"""
    center, _, _ = _center(tmp_path, {"tskx": "星骑士"})
    monkeypatch.setattr(
        center,
        "_check_unlocked",
        lambda force=True: {"games": [{
            "id": "tskx",
            "state": "current",
            "applyable": False,
            "manifestStale": True,
        }]},
    )

    class _Provider:
        """只声明使用下载清单；后台检查据此判断是否处理清单陈旧。"""

        uses_manifest = True

    monkeypatch.setattr(center, "_providers", lambda: {"tskx": _Provider()})
    calls: list[tuple[str, str, bool]] = []

    def start(game, mode=None, *, background=False):
        """记录自动更新的游戏、范围与后台标记。"""
        calls.append((game, mode, background))
        return "task-1"

    monkeypatch.setattr(center, "apply", start)
    center._background_check()

    assert calls == [("tskx", "light", True)]
    assert center._background_state["started"] == [{
        "game": "tskx",
        "task": "task-1",
        "mode": "light",
        "reason": "manifest-stale",
    }]


def test_background_loop_stops_on_request(tmp_path, monkeypatch):
    """停止信号置位后，后台循环不再触发检查。"""
    center, _, _ = _center(tmp_path, {"tskx": "星骑士"})
    checks: list[bool] = []
    monkeypatch.setattr(center, "_background_check", lambda: checks.append(True))
    center.background_interval = 0.01
    center.start_background_check()
    center.stop_background_check()

    assert checks  # 启动后至少跑过一次
    assert center._background_thread is None


def test_check_reports_plugin_import_error_as_contract_failure(tmp_path, monkeypatch):
    """插件依赖缺失时给出可读的契约错误，而不是裸的 ModuleNotFoundError。"""
    center, _, _ = _center(tmp_path, {"dotabyss": "像素深渊"})

    def fail(*args, **kwargs):
        raise ModuleNotFoundError("No module named 'msgpack'")

    monkeypatch.setattr(game_update, "load_update_providers", fail)

    with pytest.raises(game_update.GameUpdateError) as caught:
        center.check(force=True)

    assert caught.value.status == 500
    assert "读取游戏更新契约失败" in str(caught.value)
    assert "msgpack" in str(caught.value)


















def test_estimate_update_bytes_returns_none_for_unknown_new_bundle_size(tmp_path):
    """差集里有尺寸未知的新包时宁可显示未知，不给出偏小的数字。"""
    current = tmp_path / "g0001.json"
    current.write_text(json.dumps({
        "entries": [{"source_bundles": [{"name": "b1", "sha256": "same"}]}],
    }), encoding="utf-8")
    download = {
        "entries": [{"bundle_refs": [
            {"name": "b1", "bytes": 100, "sha256": "same"},
            {"name": "b9", "bytes": 0, "sha256": "new"},
        ]}],
    }
    assert game_update._estimate_update_bytes(download, current) is None

    download["entries"][0]["bundle_refs"][1] = {"name": "b9", "sha256": "new"}
    assert game_update._estimate_update_bytes(download, current) is None


def test_estimate_update_bytes_reads_missing_current_index_as_unknown(tmp_path):
    """当前索引读不出来时返回未知，不把全部下载量当增量。"""
    download = {"entries": [{"bundle_refs": [
        {"name": "b1", "bytes": 100, "sha256": "same"},
    ]}]}
    assert game_update._estimate_update_bytes(
        download, tmp_path / "missing.json"
    ) is None




























def test_rollback_switches_to_previous_new_layout_index_and_keeps_current_file(tmp_path):
    tasks = _Tasks()
    center, library_root, _ = _center(
        tmp_path,
        {"tskx": "星骑士"},
        tasks=tasks,
    )
    older_path = _write_index(library_root, "tskx", "g0001", "v1", entry_count=2)
    current_path = _write_index(library_root, "tskx", "g0002", "v2")
    _install_pointer(library_root, "tskx", "g0002", "v2")

    result = center.rollback("tskx")

    pointer = manifest.read_manifest(library_root).games[0]
    assert pointer.generation == "g0001"
    assert older_path.is_file()
    assert current_path.is_file()
    assert result == {
        "ok": True,
        "id": "tskx",
        "generation": "g0001",
        "previousGeneration": "g0002",
        "entryCount": 2,
    }


def test_rollback_without_earlier_generation_returns_409(tmp_path):
    center, library_root, _ = _center(
        tmp_path,
        {"tskx": "星骑士"},
        installed={"tskx": ("g0001", "v1")},
    )

    with pytest.raises(game_update.GameUpdateError) as caught:
        center.rollback("tskx")

    assert caught.value.status == 409
    assert str(caught.value) == "没有可回滚的上一版"
    assert manifest.read_manifest(library_root).games[0].generation == "g0001"


def test_rollback_reports_malformed_previous_index_without_switching_pointer(tmp_path):
    center, library_root, _ = _center(
        tmp_path,
        {"tskx": "星骑士"},
        installed={"tskx": ("g0002", "v2")},
    )
    broken_path = library_root / "tskx" / "index" / "g0001.json"
    broken_path.parent.mkdir(parents=True, exist_ok=True)
    broken_path.write_text("{bad json", encoding="utf-8")

    with pytest.raises(game_update.GameUpdateError) as caught:
        center.rollback("tskx")

    assert caught.value.status == 409
    assert "无法解析回滚索引" in str(caught.value)
    assert manifest.read_manifest(library_root).games[0].generation == "g0002"


def test_rollback_supports_legacy_generation_layout(tmp_path):
    center, library_root, _ = _center(tmp_path, {"dotabyss": "像素深渊"})
    _write_index(library_root, "dotabyss", "g0001", "old", layout="legacy")
    _install_pointer(library_root, "dotabyss", "g0002", "current", layout="legacy")

    result = center.rollback("dotabyss")

    assert result["generation"] == "g0001"
    assert manifest.read_manifest(library_root).games[0].generation == "g0001"
    assert (library_root / "generations/dotabyss/g0002/index.json").is_file()






def test_apply_rejects_unknown_game_with_400(tmp_path):
    center, _, _ = _center(tmp_path, {"tskx": "星骑士"})

    with pytest.raises(game_update.GameUpdateError) as caught:
        center.apply("missing")

    assert caught.value.status == 400
