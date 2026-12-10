"""``/stats.json`` 的代际完整性字段。

覆盖:全部完整、含缺口、缺 ``complete`` 字段、空代际、样例截断、原因文案与
长度截断、索引损坏、``entries`` 不是数组、空库。

口径与 :func:`core.library.manifest.activate` 一致:条目非空且全部 ``complete``
为真才算完整;``available=false`` 时 ``complete`` 是 ``null``(未知),不是
``false``(不完整)——两者不能混。
"""

import json
from pathlib import Path

import pytest

from host import stats as stats_module


@pytest.fixture(autouse=True)
def _fresh_index_cache(monkeypatch):
    """清掉 index 解析缓存:不同用例指向不同临时库,缓存会互相干扰。"""
    monkeypatch.setattr(stats_module, "_index_cache", {})


def _entry(
    key: str,
    kind: str = "chara",
    complete: bool | None = True,
    issues: list[str] | None = None,
    files: list | None = None,
) -> dict:
    """造一条索引条目;``complete=None`` 表示**不写**该字段(测 fail-closed)。

    Args:
        key: 素材 key。
        kind: 素材类别。
        complete: ``complete`` 字段的值;``None`` 表示省略该字段。
        issues: 可选 ``closure_issues``。
        files: 可选 ``files``;传 ``[{}]`` 表示"有一个文件对象"。

    Returns:
        dict: 可直接 JSON 落盘的条目。
    """
    item: dict = {
        "key": key,
        "kind": kind,
        "group": "g",
        "tags": [],
        "files": list(files or []),
        "source_bundles": [],
        "depends_on": [],
    }
    if complete is not None:
        item["complete"] = complete
    if issues is not None:
        item["closure_issues"] = issues
    return item


def _write_library(root: Path, game: str, generation: str, entries: list) -> None:
    """写一个最小库:一个代际的 ``index.json`` 与指向它的 ``manifest.json``。

    Args:
        root: 库根目录(必须已存在)。
        game: 游戏 id。
        generation: 代际 id。
        entries: 索引条目列表。

    Returns:
        None
    """
    generation_dir = root / "generations" / game / generation
    generation_dir.mkdir(parents=True)
    (generation_dir / "index.json").write_text(
        json.dumps(
            {"schema": 1, "game": game, "generation": generation, "entries": entries},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [
                    {
                        "id": game,
                        "generation": generation,
                        "path": f"generations/{game}/{generation}",
                        "source_asset_version": "v1",
                        "entry_count": len(entries),
                        "complete": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _stats_of(root: Path, game: str = "tskx") -> dict:
    """只取该游戏的统计条目。

    Args:
        root: 库根目录。
        game: 游戏 id。

    Returns:
        dict: ``/stats.json`` 里该游戏的条目。
    """
    doc = stats_module.build_stats(root, [{"id": game, "name": game}])
    return doc["games"][0]


def test_all_complete_generation_has_zero_gaps(tmp_path):
    """全部条目完整:``complete=true``、缺口 0、条目数按索引计。"""
    _write_library(tmp_path, "tskx", "g0001", [_entry("k1"), _entry("k2", "bg")])
    entry = _stats_of(tmp_path)
    assert entry["available"] is True
    assert entry["complete"] is True
    assert entry["entries"] == 2
    assert entry["gaps"] == {"count": 0, "kinds": {}, "samples": [], "truncated": False}
    assert entry["metadata"] == {"count": 0, "kinds": {}}
    assert entry["kinds"] == {"chara": 1, "bg": 1}


def test_metadata_assets_are_counted_separately_from_gaps(tmp_path):
    """Unity 编辑期数据(零文件)单独计入 metadata,不算可播内容缺口。

    星骑士的实测形态:``.asset`` / ``.mat`` / ``.prefab`` 全部没有文件,
    但它们本来就不导出;把它们算成缺口会让首页显示 1.7 万项。
    """
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("Assets/a/SpineAdjust.asset", "chara", complete=False),
            _entry("Assets/a/chara_b_Material.mat", "chara", complete=False),
            _entry("Assets/a/AE_0010.prefab", "ui", complete=False),
            _entry("Assets/a/pic.png", "bg", files=[{}]),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 0
    assert entry["gaps"]["samples"] == []
    assert entry["complete"] is True
    assert entry["metadata"] == {"count": 3, "kinds": {"chara": 2, "ui": 1}}


def test_metadata_extension_stays_a_gap_when_that_type_is_exported(tmp_path):
    """同一目录里同类扩展名只要有一条带文件,其余缺文件条目就仍是真缺口。

    像素深渊把 ``.prefab`` 导出成特效文档;那边缺文件的预制件不能被当成
    设计性元数据吞掉。
    """
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("Assets/a/ok.prefab", "other", files=[{}]),
            _entry("Assets/a/missing.prefab", "other", complete=False),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 1
    assert entry["gaps"]["kinds"] == {"other": 1}
    assert entry["metadata"]["count"] == 0


def test_metadata_prefab_in_other_directory_stays_metadata(tmp_path):
    """别的目录导出过同扩展名,不影响本目录的编辑期预制体。

    星骑士只有 ``Adventure/Effects`` 下的 ``AE_*`` 会导出粒子文档;一条导出成功
    之后,别处上万条 UI 预制体不能因此全被算成缺口。
    """
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("Assets/Effects/AE_0010.prefab", "ui", files=[{}]),
            _entry("Assets/Prefab/IconHide.prefab", "ui", complete=False),
            _entry("Assets/Other/Elsewhere.prefab", "ui", complete=False),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 0
    assert entry["metadata"] == {"count": 2, "kinds": {"ui": 2}}


def test_movie_and_font_files_stay_gaps(tmp_path):
    """``.mp4`` / ``.otf`` 是可导出的真实素材,零文件就是缺口。

    这两类正是"扩大采集范围"要补的对象,不能被元数据口径吞掉。
    """
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("Assets/a/FHD_c1_c2.mp4", "anim", complete=False),
            _entry("Assets/Fonts/Jost-700-Bold.otf", "font", complete=False),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 2
    assert entry["gaps"]["kinds"] == {"anim": 1, "font": 1}
    assert entry["metadata"]["count"] == 0


def test_metadata_with_closure_issue_stays_a_gap(tmp_path):
    """上游给了闭包原因就不能按"设计性缺口"吞掉,仍要报出来。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry("Assets/a/x.prefab", "ui", complete=False, issues=["缺 Texture2D x"])],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 1
    assert entry["gaps"]["samples"][0]["reason"] == "缺 Texture2D x"
    assert entry["metadata"]["count"] == 0


def test_incomplete_entry_is_counted_and_listed_with_reason(tmp_path):
    """一条不完整:计数 1,样例带 key/kind/原因(取自 closure_issues)。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry("k1"), _entry("k2", "cutin", complete=False, issues=["缺 bundle: b1"])],
    )
    entry = _stats_of(tmp_path)
    assert entry["complete"] is False
    assert entry["gaps"]["count"] == 1
    assert entry["gaps"]["kinds"] == {"cutin": 1}
    assert entry["gaps"]["samples"] == [
        {"key": "k2", "kind": "cutin", "reason": "缺 bundle: b1"}
    ]
    assert entry["gaps"]["truncated"] is False


def test_missing_complete_field_counts_as_gap(tmp_path):
    """缺 ``complete`` 字段按缺口处理(不把不确定当完整),原因给兜底文案。"""
    _write_library(tmp_path, "tskx", "g0001", [_entry("k1", complete=None)])
    entry = _stats_of(tmp_path)
    assert entry["complete"] is False
    assert entry["gaps"]["count"] == 1
    assert entry["gaps"]["samples"][0]["reason"] == stats_module.GAP_REASON_UNKNOWN


def test_empty_generation_is_not_complete(tmp_path):
    """空代际不算完整(``all([])`` 恒真的坑),但没有缺口条目。"""
    _write_library(tmp_path, "tskx", "g0001", [])
    entry = _stats_of(tmp_path)
    assert entry["entries"] == 0
    assert entry["complete"] is False
    assert entry["gaps"]["count"] == 0


def test_gaps_are_grouped_by_kind(tmp_path):
    """多个 kind 的缺口分别计数,``kinds`` 汇总与条目数一致。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("a", "chara", complete=False),
            _entry("b", "chara", complete=False),
            _entry("c", "anim", complete=False),
            _entry("d", "bg"),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 3
    assert entry["gaps"]["kinds"] == {"chara": 2, "anim": 1}


def test_samples_are_truncated_at_the_limit(tmp_path, monkeypatch):
    """样例超过上限时只给前 N 条,并标 ``truncated``。"""
    monkeypatch.setattr(stats_module, "GAP_SAMPLE_LIMIT", 2)
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry(f"k{i}", complete=False) for i in range(3)],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["count"] == 3
    assert len(entry["gaps"]["samples"]) == 2
    assert entry["gaps"]["truncated"] is True


def test_reason_text_is_clipped(tmp_path):
    """超长 ``closure_issues`` 截断到上限,不把整段自由文本塞进响应。"""
    long_reason = "x" * (stats_module.GAP_REASON_LIMIT + 50)
    _write_library(
        tmp_path, "tskx", "g0001", [_entry("k1", complete=False, issues=[long_reason])]
    )
    entry = _stats_of(tmp_path)
    assert len(entry["gaps"]["samples"][0]["reason"]) == stats_module.GAP_REASON_LIMIT


def test_unreadable_index_is_unknown_not_incomplete(tmp_path):
    """索引解析失败:``available=false``、``complete=null``(未知,不是不完整)。"""
    generation_dir = tmp_path / "generations" / "tskx" / "g0001"
    generation_dir.mkdir(parents=True)
    (generation_dir / "index.json").write_text("{ 不是 JSON", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [
                    {
                        "id": "tskx",
                        "generation": "g0001",
                        "path": "generations/tskx/g0001",
                        "source_asset_version": "v1",
                        "entry_count": 1,
                        "complete": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    entry = _stats_of(tmp_path)
    assert entry["available"] is False
    assert entry["complete"] is None
    assert entry["entries"] == 0


def test_entries_not_a_list_is_unknown(tmp_path):
    """``entries`` 不是数组:读不出统计,按未知处理而不是零缺口。"""
    generation_dir = tmp_path / "generations" / "tskx" / "g0001"
    generation_dir.mkdir(parents=True)
    (generation_dir / "index.json").write_text(
        json.dumps({"schema": 1, "generation": "g0001", "entries": {"a": 1}}),
        encoding="utf-8",
    )
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [
                    {
                        "id": "tskx",
                        "generation": "g0001",
                        "path": "generations/tskx/g0001",
                        "source_asset_version": "v1",
                        "entry_count": 1,
                        "complete": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    entry = _stats_of(tmp_path)
    assert entry["available"] is False
    assert entry["complete"] is None


def test_missing_library_reports_unknown(tmp_path):
    """没有 ``manifest.json`` 的空库:``available=false``、``complete=null``。"""
    entry = _stats_of(tmp_path)
    assert entry["available"] is False
    assert entry["complete"] is None
    assert entry["gaps"]["count"] == 0


def test_forget_drops_only_that_game(tmp_path, monkeypatch):
    """``forget`` 只清该游戏的缓存条目,别的游戏与无关路径原样保留。"""
    tskx_gen = str(tmp_path / "generations" / "tskx")
    tskx_index = str(tmp_path / "generations" / "tskx" / "g0001" / "index.json")
    aoharu_gen = str(tmp_path / "generations" / "aoharu")
    monkeypatch.setattr(stats_module, "_unique_cache", {tskx_gen: (1, 10), aoharu_gen: (1, 20)})
    monkeypatch.setattr(stats_module, "_index_cache", {tskx_index: (1, 2, {"x": 1})})
    monkeypatch.setattr(
        stats_module,
        "_disk_cache",
        {tskx_gen: {"mtime_ns": 1, "bytes": 10}, aoharu_gen: {"mtime_ns": 1, "bytes": 20}},
    )
    # 磁盘缓存回写要落到临时目录,不碰用户数据目录。
    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path / "cache"))

    dropped = stats_module.forget(tmp_path, "tskx")
    assert dropped == 3
    assert tskx_gen not in stats_module._unique_cache
    assert tskx_index not in stats_module._index_cache
    assert tskx_gen not in stats_module._disk_cache
    assert stats_module._unique_cache[aoharu_gen] == (1, 20)
    assert stats_module._disk_cache[aoharu_gen]["bytes"] == 20


def test_forget_with_nothing_cached_is_zero(tmp_path, monkeypatch):
    """没有任何缓存条目时返回 0,不写磁盘缓存。"""
    monkeypatch.setattr(stats_module, "_unique_cache", {})
    monkeypatch.setattr(stats_module, "_index_cache", {})
    monkeypatch.setattr(stats_module, "_disk_cache", {})
    monkeypatch.setenv("DSV_STATS_CACHE_DIR", str(tmp_path / "cache"))

    assert stats_module.forget(tmp_path, "tskx") == 0
    assert not (tmp_path / "cache" / stats_module.DISK_CACHE_NAME).exists()


def test_installed_flag_separates_missing_from_broken(tmp_path):
    """``installed`` 把「没装」与「装了但索引损坏」分开:两者都不可用,但只有后者是坏的。"""
    entry = _stats_of(tmp_path)
    assert entry["installed"] is False
    assert entry["available"] is False

    generation_dir = tmp_path / "generations" / "tskx" / "g0001"
    generation_dir.mkdir(parents=True)
    # 有清单条目、但索引是坏的:installed 仍为真,让界面能区分"损坏"与"未安装"。
    (generation_dir / "index.json").write_text("{", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [
                    {
                        "id": "tskx",
                        "generation": "g0001",
                        "path": "generations/tskx/g0001",
                        "source_asset_version": "v1",
                        "entry_count": 1,
                        "complete": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    broken = _stats_of(tmp_path)
    assert broken["installed"] is True
    assert broken["available"] is False
    assert broken["complete"] is None


def test_stats_reads_versioned_index_and_counts_active_game_tree(tmp_path):
    """活树统计读取版本化索引，并按游戏目录计算占用。"""
    game_root = tmp_path / "tskx"
    index_dir = game_root / "index"
    index_dir.mkdir(parents=True)
    asset = game_root / "assets" / "bg" / "bucket" / "scene.png"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"asset")
    index_path = index_dir / "g0004.json"
    index_path.write_text(
        json.dumps({
            "schema": 1,
            "game": "tskx",
            "generation": "g0004",
            "source": {"asset_version": "v1", "catalog_hash": "hash"},
            "entries": [{
                "key": "scene",
                "kind": "bg",
                "files": [{"path": "assets/bg/bucket/scene.png", "role": "texture", "bytes": 5, "sha256": "0" * 64}],
                "complete": True,
            }],
        }),
        encoding="utf-8",
    )
    (game_root / "story").mkdir()
    (game_root / "story" / "catalog.json").write_text("{}", encoding="utf-8")
    legacy = tmp_path / "generations" / "tskx" / "g0003"
    legacy.mkdir(parents=True)
    (legacy / "old.bin").write_bytes(b"old legacy data")
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "schema": 1,
            "tool_version": "0.0.1",
            "generated_at": "2026-01-01T00:00:00Z",
            "games": [{
                "id": "tskx",
                "generation": "g0004",
                "path": "tskx",
                "source_asset_version": "v1",
                "entry_count": 1,
                "complete": True,
                "index": "tskx/index/g0004.json",
            }],
        }),
        encoding="utf-8",
    )

    entry = _stats_of(tmp_path)

    assert entry["available"] is True
    assert entry["generation"] == "g0004"
    assert entry["bytes"] == sum(path.stat().st_size for path in game_root.rglob("*") if path.is_file())
    assert entry["bytes"] < sum(path.stat().st_size for path in tmp_path.rglob("*") if path.is_file())


def test_kind_progress_complete_generation_matches_kinds(tmp_path):
    """全完整代际:每个 kind 的 ``total == done``,``total`` 与 ``kinds`` 一致。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry("k1", "chara"), _entry("k2", "bg"), _entry("k3", "bg")],
    )
    entry = _stats_of(tmp_path)
    assert entry["kindProgress"] == {
        "bg": {"total": 2, "done": 2},
        "chara": {"total": 1, "done": 1},
    }
    for kind, total in entry["kinds"].items():
        assert entry["kindProgress"][kind]["total"] == total


def test_kind_progress_subtracts_kind_gaps(tmp_path):
    """有缺口:对应 kind 的 ``done == total - 缺口数``,且 ``done < total``。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("a", "chara"),
            _entry("b", "chara", complete=False),
            _entry("c", "chara", complete=False),
            _entry("d", "bg"),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["gaps"]["kinds"] == {"chara": 2}
    assert entry["kindProgress"]["chara"] == {"total": 3, "done": 1}
    assert entry["kindProgress"]["chara"]["done"] < entry["kindProgress"]["chara"]["total"]
    assert entry["kindProgress"]["bg"] == {"total": 1, "done": 1}


def test_kind_progress_counts_metadata_as_done(tmp_path):
    """metadata 条目按完成计:不扣 done,与 ``complete`` 的口径一致。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [
            _entry("Assets/a/SpineAdjust.asset", "chara", complete=False),
            _entry("Assets/a/chara_b_Material.mat", "chara", complete=False),
            _entry("Assets/a/pic.png", "bg", files=[{}]),
        ],
    )
    entry = _stats_of(tmp_path)
    assert entry["complete"] is True
    assert entry["metadata"]["count"] == 2
    assert entry["kindProgress"]["chara"] == {"total": 2, "done": 2}
    assert entry["kindProgress"]["bg"] == {"total": 1, "done": 1}


def test_kind_progress_non_dict_entries_join_other(tmp_path):
    """非 dict 条目并入 ``"other"`` 的 total 与缺口,``done`` 不为负。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry("k1", "chara"), _entry("k2", "other"), ["not-a-dict"], 7],
    )
    entry = _stats_of(tmp_path)
    assert entry["kinds"] == {"chara": 1, "other": 1}
    assert entry["gaps"]["kinds"] == {"other": 2}
    assert entry["kindProgress"]["other"] == {"total": 3, "done": 1}
    assert entry["kindProgress"]["chara"] == {"total": 1, "done": 1}
    for progress in entry["kindProgress"].values():
        assert 0 <= progress["done"] <= progress["total"]


def test_kind_progress_keys_are_sorted(tmp_path):
    """``kindProgress`` 键按字母序输出,保证 JSON 稳定。"""
    _write_library(
        tmp_path,
        "tskx",
        "g0001",
        [_entry("a", "voice"), _entry("b", "bg"), _entry("c", "chara")],
    )
    entry = _stats_of(tmp_path)
    assert list(entry["kindProgress"]) == ["bg", "chara", "voice"]


def test_kind_progress_empty_generation_is_empty(tmp_path):
    """空代际:``kindProgress`` 为 ``{}``(不是 ``null``)。"""
    _write_library(tmp_path, "tskx", "g0001", [])
    entry = _stats_of(tmp_path)
    assert entry["entries"] == 0
    assert entry["kindProgress"] == {}


def test_kind_progress_unreadable_index_is_empty(tmp_path):
    """索引读不出:``available=false`` 且 ``kindProgress`` 为 ``{}``。"""
    generation_dir = tmp_path / "generations" / "tskx" / "g0001"
    generation_dir.mkdir(parents=True)
    (generation_dir / "index.json").write_text("{ 不是 JSON", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "tool_version": "0.0.1",
                "generated_at": "2026-01-01T00:00:00Z",
                "games": [
                    {
                        "id": "tskx",
                        "generation": "g0001",
                        "path": "generations/tskx/g0001",
                        "source_asset_version": "v1",
                        "entry_count": 1,
                        "complete": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    entry = _stats_of(tmp_path)
    assert entry["available"] is False
    assert entry["kindProgress"] == {}
