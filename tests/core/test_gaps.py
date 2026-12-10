"""缺口归因用例。

覆盖:八种归因各自的触发条件与判定优先级、前缀匹配的标注、浅层不越权下结论、
深挖才区分「取得到字节」与「取不到」、报告的分组/样例/上限、错误路径、
两份报告的增减对比。

包读取器全部用假实现(``BundleScan``),不碰真包 —— 归因是纯逻辑,不该依赖
UnityPy 才能测。
"""

import json

import pytest

from core.library import manifest
from core.library.gaps import (
    REASON_ORDER,
    REASONS,
    BundleScan,
    GapReportError,
    build_gap_report,
    classify_entry,
    compare_reports,
    entry_stem,
)
from core.library.schema import Manifest, ManifestGame


def _entry(
    key: str,
    *,
    kind: str = "bg",
    bundles=("a.bundle",),
    complete: bool = False,
    depends=(),
    issues=(),
) -> dict:
    """造一条索引条目(字段与 ``index.json`` 里的一致)。

    Args:
        key: 条目 key。
        kind: 内容类别。
        bundles: ``source_bundles`` 里的包名。
        complete: 是否完整(``True`` 的条目不该进归因)。
        depends: ``depends_on`` 的 key 列表。
        issues: ``closure_issues`` 列表。

    Returns:
        dict: 可直接塞进 ``entries`` 的字典。
    """
    return {
        "key": key,
        "kind": kind,
        "group": "grp",
        "tags": [],
        "files": [],
        "source_bundles": [{"name": name, "sha256": ""} for name in bundles],
        "depends_on": list(depends),
        "complete": complete,
        "ext": {},
        "closure_issues": list(issues),
    }


def _library(root, game: str, gen: str, entries: list[dict]) -> None:
    """把一个代际写成激活代际(目录 + ``index.json`` + ``manifest.json``)。

    Args:
        root: 库根目录。
        game: 游戏 id。
        gen: 代际 id。
        entries: 索引条目。

    Returns:
        None
    """
    gen_dir = root / "generations" / game / gen
    gen_dir.mkdir(parents=True)
    (gen_dir / "index.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "game": game,
                "generation": gen,
                "source": {"asset_version": "v1", "catalog_hash": "h"},
                "entries": entries,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    manifest.write_manifest_atomic(
        root,
        Manifest(
            1,
            "0.0.0",
            "2026-11-03T00:00:00Z",
            [
                ManifestGame(
                    game,
                    gen,
                    f"generations/{game}/{gen}",
                    "v1",
                    len(entries),
                    False,
                )
            ],
        ),
    )


def _reader(table: dict[str, BundleScan]):
    """按包文件名查表的假读取器(表里没有就抛,模拟文件不存在)。

    Args:
        table: 包文件名 → 扫描结果。

    Returns:
        Callable: 符合 :data:`core.library.gaps.BundleReader` 的函数。
    """

    def read(path, stems=frozenset()):
        return table[path.name]

    return read


# --- 归因口径 ---------------------------------------------------------------


def test_reason_order_is_the_declared_priority():
    """归因顺序就是优先级:报告与比较都按它输出,顺序漂移会改变判定语义。"""
    assert tuple(REASONS) == REASON_ORDER
    assert REASON_ORDER[0] == "closure-broken"
    assert len(REASON_ORDER) == 8


def test_entry_stem_takes_last_segment_without_extension():
    """包内对象名取末段并去掉扩展名,与导出侧的匹配口径一致。"""
    assert entry_stem("Assets/Res/EM_001/EM_001_Atlas.asset") == "EM_001_Atlas"
    assert entry_stem("Boss.book") == "Boss"
    assert entry_stem("") == ""


def test_closure_issue_wins_over_everything_else():
    """索引自己说闭包没解完时,后面所有证据都不用看了。"""
    entry = _entry("a/b.png", bundles=(), issues=["unresolved:dep.bundle"])
    reason, detail = classify_entry(entry, key_set=frozenset(), scans={}, deep=False)
    assert reason == "closure-broken"
    assert "unresolved:dep.bundle" in detail


def test_dangling_dependency_is_closure_broken():
    """依赖的 key 不在索引里 = 闭包断裂(即使没有 closure_issues)。"""
    entry = _entry("a/b.png", depends=["missing/key.png"])
    reason, detail = classify_entry(entry, key_set=frozenset({"a/b.png"}), scans={}, deep=False)
    assert reason == "closure-broken"
    assert "missing/key.png" in detail


def test_missing_dependency_is_not_reported_when_present():
    """依赖在索引里就不该报闭包断裂(否则会把正常条目误伤成断裂)。"""
    entry = _entry("a/b.png", depends=["a/c.png"], bundles=())
    reason, _ = classify_entry(entry, key_set=frozenset({"a/b.png", "a/c.png"}), scans={}, deep=False)
    assert reason == "source-missing"


def test_entry_without_bundles_is_source_missing():
    """没有包引用 = 清单没告诉我们要去哪找,按源站缺失报,不猜成下载失败。"""
    reason, detail = classify_entry(_entry("a/b.png", bundles=()), key_set=frozenset(), scans={}, deep=False)
    assert reason == "source-missing"
    assert "source_bundles" in detail


def test_package_not_in_cache_is_download_failed():
    """代际引用的包不在本地缓存 —— 这是唯一能证明「下载失败」的证据。"""
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans={}, deep=False)
    assert reason == "download-failed"
    assert "a.bundle" in detail


def test_broken_package_is_unreadable():
    """包在,但解析失败:坏包要单独成一类,不能混进「源站没有」。"""
    scans = {"a.bundle": BundleScan(error="ValueError: bad header")}
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "unreadable-bundle"
    assert "a.bundle" in detail


def test_object_absent_from_package_is_source_missing():
    """包能读,但里面没有这个对象名 —— 源站确实没这个资源。"""
    scans = {"a.bundle": BundleScan(objects={"other": ["Texture2D"]})}
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "source-missing"
    assert "b" in detail


def test_non_exportable_type_is_rule_gap():
    """对象在包里,但类型不在导出规则覆盖范围内 —— 这才是「规则漏采」。"""
    scans = {"a.bundle": BundleScan(objects={"b": ["MonoBehaviour"]})}
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "rule-gap"
    assert "MonoBehaviour" in detail
    assert "前缀匹配" not in detail


def test_rule_gap_from_prefix_hit_is_marked():
    """前缀命中只证明「有同前缀的兄弟对象」,报告要标明,免得当成精确命中。"""
    scans = {"a.bundle": BundleScan(objects={"b.book": ["MonoBehaviour"]})}
    reason, detail = classify_entry(_entry("a/b.asset"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "rule-gap"
    assert "前缀匹配" in detail


def test_exact_match_beats_prefix_match():
    """同包内既有精确同名对象又有同前缀对象时,按精确那个的类型判定。"""
    scans = {
        "a.bundle": BundleScan(objects={"b": ["Texture2D"], "b_extra": ["MonoBehaviour"]})
    }
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "needs-deep"
    assert "前缀匹配" not in detail


def test_shallow_refuses_to_conclude():
    """浅层只能证明「对象在」,证明不了「为什么没落地」—— 故意留成 needs-deep。"""
    scans = {"a.bundle": BundleScan(objects={"b": ["Texture2D"]})}
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=False)
    assert reason == "needs-deep"
    assert "未做字节校验" in detail


def test_deep_with_bytes_is_not_captured():
    """deep 且能取出非空字节 = 当时采集没落地(数据其实拿得到)。"""
    scans = {"a.bundle": BundleScan(objects={"b": ["Texture2D"]}, blobs={"b": b"\x89PNG"})}
    reason, detail = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=True)
    assert reason == "not-captured"
    assert "4 B" in detail


def test_deep_without_bytes_is_verify_mismatch():
    """deep 但取不到非空字节 = 校验不符(对象在,数据取不出来)。"""
    scans = {"a.bundle": BundleScan(objects={"b": ["Texture2D"]})}
    reason, _ = classify_entry(_entry("a/b.png"), key_set=frozenset(), scans=scans, deep=True)
    assert reason == "verify-mismatch"


# --- 报告组装 ---------------------------------------------------------------


def test_report_counts_kinds_and_samples(tmp_path):
    """报告把条目按归因与 kind 双维度计数,样例按上限截断。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(
        root,
        "tskx",
        "g0001",
        [
            _entry("a/have.png", kind="bg"),
            _entry("a/rule.png", kind="chara"),
            _entry("a/gone.png", kind="chara"),
            _entry("a/done.png", kind="bg", complete=True),  # 完整条目不该进归因
        ],
    )
    reader = _reader(
        {
            "a.bundle": BundleScan(
                objects={"have": ["Texture2D"], "rule": ["Material"]}, blobs={}
            )
        }
    )
    report = build_gap_report(
        root, "tskx", bundle_dir=cache, reader=reader, sample_limit=1
    )

    assert report["schema"] == 1
    assert report["generation"] == "g0001"
    assert report["mode"] == "shallow"
    assert report["totals"] == {
        "entries": 4,
        "complete": 1,
        "gaps": 3,
        "packages": 1,
        "packagesUnreadable": 0,
        "reasons": {"rule-gap": 1, "source-missing": 1, "needs-deep": 1},
    }
    assert report["reasons"]["rule-gap"] == {
        "label": "规则漏采",
        "entries": 1,
        "kinds": {"chara": 1},
        "share": round(1 / 3, 4),
    }
    assert report["byKind"]["chara"] == {"rule-gap": 1, "source-missing": 1}
    # 上限 1 条:三类各留一条样例,不多留。
    assert {reason: len(rows) for reason, rows in report["samples"].items()} == {
        "rule-gap": 1,
        "source-missing": 1,
        "needs-deep": 1,
    }
    assert report["samples"]["rule-gap"][0]["key"] == "a/rule.png"
    # 上限写进报告:读者能和 entries 一比就看出样例有没有被截断。
    assert report["sampleLimit"] == 1


def test_report_lists_unreadable_packages(tmp_path):
    """坏包单独列出:它们让归因结论不可信,必须能一眼看到。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [_entry("a/b.png")])
    report = build_gap_report(
        root,
        "tskx",
        bundle_dir=cache,
        reader=_reader({"a.bundle": BundleScan(error="ValueError: bad header")}),
    )
    assert report["totals"]["packagesUnreadable"] == 1
    assert report["unreadablePackages"] == ["a.bundle"]
    assert report["totals"]["reasons"] == {"unreadable-bundle": 1}


def test_report_survives_a_broken_package(tmp_path):
    """读取器抛异常不能让整份报告失败 —— 那正是 unreadable-bundle 要报的事实。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [_entry("a/b.png")])

    def boom(path, stems=frozenset()):
        raise RuntimeError("解析炸了")

    report = build_gap_report(root, "tskx", bundle_dir=cache, reader=boom)
    assert report["totals"]["reasons"] == {"unreadable-bundle": 1}


def test_deep_passes_only_gap_stems_to_reader(tmp_path):
    """deep 只把缺口条目的对象名交给读取器:完整条目没必要再取一遍字节。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(
        root,
        "tskx",
        "g0001",
        [
            _entry("a/need.png", complete=False),
            _entry("a/done.png", complete=True),
        ],
    )
    seen: list[frozenset] = []

    def reader(path, stems=frozenset()):
        seen.append(stems)
        return BundleScan(objects={"need": ["Texture2D"]}, blobs={"need": b"png"})

    report = build_gap_report(root, "tskx", bundle_dir=cache, reader=reader, deep=True)
    # 只有缺口条目 "need" 要取字节;"done" 完整,不该出现在 stems 里。
    assert seen == [frozenset({"need"})]
    assert report["mode"] == "deep"
    assert report["totals"]["reasons"] == {"not-captured": 1}


def test_shallow_passes_no_stems(tmp_path):
    """浅层不要求取字节,传给读取器的 stems 必须是空集。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [_entry("a/need.png")])
    seen: list[frozenset] = []

    def reader(path, stems=frozenset()):
        seen.append(stems)
        return BundleScan(objects={"need": ["Texture2D"]})

    build_gap_report(root, "tskx", bundle_dir=cache, reader=reader)
    assert seen == [frozenset()]


def test_report_progress_reaches_total(tmp_path):
    """进度回调要从 1 走到总数,命令行据此画进度。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(
        root,
        "tskx",
        "g0001",
        [_entry("a/x.png", bundles=("a.bundle",)), _entry("b/y.png", bundles=("b.bundle",))],
    )
    steps: list[tuple[int, int]] = []
    build_gap_report(
        root,
        "tskx",
        bundle_dir=cache,
        reader=_reader({"a.bundle": BundleScan(), "b.bundle": BundleScan()}),
        on_progress=lambda done, total: steps.append((done, total)),
    )
    assert steps == [(1, 2), (2, 2)]


def test_explicit_index_path_overrides_manifest(tmp_path):
    """给了 ``index_path`` 就按它读,不再走清单(便于对旧代际单独出报告)。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [_entry("a/b.png")])
    other = tmp_path / "other.json"
    other.write_text(
        json.dumps({"game": "tskx", "generation": "g0099", "entries": []}),
        encoding="utf-8",
    )
    report = build_gap_report(root, "tskx", bundle_dir=cache, reader=_reader({}), index_path=other)
    assert report["generation"] == "g0099"
    assert report["totals"]["gaps"] == 0


def test_missing_manifest_is_reported(tmp_path):
    """库清单缺失时明确报错,不静默出空报告。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    with pytest.raises(GapReportError, match="清单读不出"):
        build_gap_report(tmp_path / "lib", "tskx", bundle_dir=cache, reader=_reader({}))


def test_missing_generation_for_game_is_reported(tmp_path):
    """清单在但该游戏没有激活代际 —— 也不能当成「没有缺口」。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    root.mkdir()
    manifest.write_manifest_atomic(
        root, Manifest(1, "0.0.0", "2026-11-03T00:00:00Z", [])
    )
    with pytest.raises(GapReportError, match="没有 tskx 的当前索引"):
        build_gap_report(root, "tskx", bundle_dir=cache, reader=_reader({}))


def test_broken_index_json_is_reported(tmp_path):
    """索引不是合法 JSON 时报错,并带上路径(否则用户不知道去看哪个文件)。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [])
    (root / "generations" / "tskx" / "g0001" / "index.json").write_text("{", encoding="utf-8")
    with pytest.raises(GapReportError, match="合法 JSON"):
        build_gap_report(root, "tskx", bundle_dir=cache, reader=_reader({}))


def test_index_without_entries_is_reported(tmp_path):
    """``entries`` 不是数组时报错 —— 空库与坏库必须可区分。"""
    cache = tmp_path / "cache"
    cache.mkdir()
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [])
    (root / "generations" / "tskx" / "g0001" / "index.json").write_text(
        json.dumps({"game": "tskx", "generation": "g0001"}), encoding="utf-8"
    )
    with pytest.raises(GapReportError, match="没有 entries"):
        build_gap_report(root, "tskx", bundle_dir=cache, reader=_reader({}))


def test_missing_bundle_cache_is_reported(tmp_path):
    """缓存目录不存在时报错:少了包,全部缺口都会被误判成下载失败。"""
    root = tmp_path / "lib"
    _library(root, "tskx", "g0001", [_entry("a/b.png")])
    with pytest.raises(GapReportError, match="缓存目录不存在"):
        build_gap_report(root, "tskx", bundle_dir=tmp_path / "nope", reader=_reader({}))


def test_gaps_uses_versioned_active_index(tmp_path):
    """缺口报告定位清单指向的版本化索引，而不是旧代际路径。"""
    from core.library import schema
    from core.library.gaps import _active_index
    from core.library.writer import GenerationWriter

    writer = GenerationWriter(tmp_path, "tskx", "g0007")
    index = writer.write_index(schema.SourceRef("v1", "hash"), [])
    writer.commit(index)
    cache = tmp_path / "cache"
    cache.mkdir()

    assert _active_index(tmp_path, "tskx") == tmp_path / "tskx" / "index" / "g0007.json"


# --- 前后对比 ---------------------------------------------------------------


def _report(game: str, generation: str, reasons: dict[str, int]) -> dict:
    """造一份最小可比的报告(只保留比较用得上的字段)。

    Args:
        game: 游戏 id。
        generation: 代际 id。
        reasons: 归因键 → 条数。

    Returns:
        dict: 报告骨架。
    """
    return {
        "game": game,
        "generation": generation,
        "generatedAt": "2026-11-01T00:00:00Z",
        "mode": "shallow",
        "reasons": {reason: {"label": REASONS[reason], "entries": n} for reason, n in reasons.items()},
    }


def test_compare_reports_shows_delta():
    """对比只算各归因的增减:修复前 13400 条规则漏采 → 修复后 12000 条。"""
    diff = compare_reports(
        _report("tskx", "g0002", {"rule-gap": 12000, "source-missing": 10}),
        _report("tskx", "g0001", {"rule-gap": 13400}),
    )
    assert diff["baseline"] == {
        "generation": "g0001",
        "generatedAt": "2026-11-01T00:00:00Z",
        "mode": "shallow",
    }
    assert diff["delta"]["rule-gap"]["change"] == -1400
    assert diff["delta"]["source-missing"] == {
        "label": "源站没有",
        "before": 0,
        "after": 10,
        "change": 10,
    }
    # 只在一边出现的归因也要进 delta(修复可能引入新类型)。
    assert diff["totalChange"] == -1390


def test_compare_reports_rejects_cross_game():
    """跨游戏比较没有意义(归因口径不同),必须拒绝而不是照算。"""
    with pytest.raises(GapReportError, match="游戏不同"):
        compare_reports(
            _report("tskx", "g0001", {"rule-gap": 1}),
            _report("dotabyss", "g0001", {"rule-gap": 2}),
        )


def test_compare_reports_ignores_malformed_rows():
    """基线里坏掉的归因行按 0 处理,不让一份半截报告把比较搞崩。"""
    broken = _report("tskx", "g0001", {})
    broken["reasons"] = {"rule-gap": {"entries": "13400"}}
    diff = compare_reports(_report("tskx", "g0002", {"rule-gap": 5}), broken)
    assert diff["delta"]["rule-gap"]["before"] == 0
    assert diff["delta"]["rule-gap"]["change"] == 5
