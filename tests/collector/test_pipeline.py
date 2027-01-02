import json
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from collector.cli import main
from collector.pipeline import (
    AssetVersionDriftError,
    CorruptGenerationError,
    DuplicateKeys,
    IndexMissing,
    Scope,
    ScopeAlternative,
    _assemble_entries,
    _ensure_unique_keys,
    _export_selected_streaming,
    _is_full_scope,
    _read_view_overlay,
    _refresh_roles,
    _retarget_view_overlay,
    _select_entries,
    _view_overlay_path,
    _write_back_bundle_refs,
    _write_view_overlay,
    atomic_write_json,
    collect,
    merge_bundle_measurements,
    merge_index_measurements,
    publish_overlay_patch,
)
from collector.pipeline.download import _fetch_bundle_bytes
from collector.pipeline.reuse import _reusable_entries
from collector.unity import ExportResult
from core.library import manifest
from core.library.schema import GenerationIndex, IndexEntry, LibraryFile, SourceRef
from core.library.verify import VerifyReport, verify_generation
from core.library.writer import GenerationWriter
from tests.conftest import KNOWN_BUNDLE, KNOWN_GROUP, KNOWN_KEY


class Boom:
    def open(self, req, timeout=None): raise urllib.error.URLError("offline")


def _scope_entries():
    """返回覆盖组、段和 kind 组合的最小筛选夹具。"""
    return [
        {"key": "a-story", "kind": "story", "section": "adventure", "group": "g1", "role": "data"},
        {"key": "a-bg", "kind": "bg", "section": "adventure", "group": "g1", "role": "texture"},
        {"key": "b-story", "kind": "story", "section": "stills", "group": "g2", "role": "data"},
        {"key": "c-voice", "kind": "voice", "section": "sound", "group": "g3", "role": "audio"},
    ]


class _RoleModule:
    """只为角色对齐测试准备的最小模块替身。"""

    def __init__(self, mapping, opt_in=True):
        self._mapping = mapping
        self.refresh_roles_from_classifier = opt_in

    def classify(self, key):
        return self._mapping.get(key)


def test_refresh_roles_applies_current_classifier_to_selected_entries():
    """分类口径升级后,旧清单里的 other 要能变成 font,否则新导出分支永远轮不到。"""
    entries = [{"key": "Assets/Fonts/A.otf", "role": "other"},
               {"key": "Assets/x.png", "role": "texture"},
               {"key": "unknown", "role": "data"}]
    module = _RoleModule({
        "Assets/Fonts/A.otf": {"role": "font"},
        "Assets/x.png": {"role": "texture"},
    })
    _refresh_roles(entries, module)
    assert [entry["role"] for entry in entries] == ["font", "texture", "data"]


def test_refresh_roles_stays_off_without_the_module_opt_in():
    """未声明的模块不受影响,避免按本机快照生成清单的游戏被改角色。"""
    entries = [{"key": "Assets/Fonts/A.otf", "role": "other"}]
    _refresh_roles(entries, _RoleModule({"Assets/Fonts/A.otf": {"role": "font"}}, opt_in=False))
    assert entries[0]["role"] == "other"


def test_select_entries_empty_kinds_keeps_previous_full_selection():
    """``kinds=[]`` 不增加筛选条件,结果与改动前一致。"""
    selected = _select_entries(_scope_entries(), Scope())
    assert [entry["key"] for entry in selected] == ["a-bg", "a-story", "c-voice", "b-story"]


def test_select_entries_only_kinds_filters_all_sections_and_groups():
    """只给 ``kinds`` 时按 kind 从全量条目中筛选。"""
    selected = _select_entries(_scope_entries(), Scope(kinds=["story"]))
    assert {entry["key"] for entry in selected} == {"a-story", "b-story"}


def test_select_entries_sections_and_kinds_are_and_narrowing():
    """``sections`` 与 ``kinds`` 同时存在时按 AND 收窄。"""
    selected = _select_entries(_scope_entries(), Scope(sections=["adventure"], kinds=["story"]))
    assert [entry["key"] for entry in selected] == ["a-story"]


def test_select_entries_groups_and_kinds_are_and_narrowing():
    """``groups`` 与 ``kinds`` 同时存在时按 AND 收窄。"""
    selected = _select_entries(_scope_entries(), Scope(groups=["g1"], kinds=["story"]))
    assert [entry["key"] for entry in selected] == ["a-story"]


def test_select_entries_group_section_or_is_preserved_before_kind_narrowing():
    """``(groups OR sections) AND kinds`` 保留原有组段 OR 语义。"""
    selected = _select_entries(
        _scope_entries(),
        Scope(groups=["g1"], sections=["stills"], kinds=["story"]),
    )
    assert {entry["key"] for entry in selected} == {"a-story", "b-story"}


def test_select_entries_alternatives_are_union_of_and_groups():
    """候选组之间取并集,每组内部取交集。"""
    selected = _select_entries(
        _scope_entries(),
        Scope(alternatives=(
            ScopeAlternative(sections=("stills",)),
            ScopeAlternative(prefixes=("a-",)),
        )),
    )
    assert {entry["key"] for entry in selected} == {"a-story", "a-bg", "b-story"}


def test_select_entries_top_level_still_intersects_alternatives():
    """顶层 kind 与候选组取交集,候选组不能放宽其他条件。"""
    selected = _select_entries(
        _scope_entries(),
        Scope(
            kinds=["story"],
            alternatives=(ScopeAlternative(prefixes=("a-",)),),
        ),
    )
    assert [entry["key"] for entry in selected] == ["a-story"]


def test_scope_rejects_non_alternative_objects():
    """alternatives 只接受 ScopeAlternative,不静默收下字典。"""
    with pytest.raises(ValueError):
        Scope(alternatives=({"sections": ["stills"]},))


def test_select_entries_kind_comparison_is_case_insensitive():
    """kind 比较统一转小写,条目与范围大小写不同时仍命中。"""
    selected = _select_entries(_scope_entries(), Scope(kinds=["StOrY"]))
    assert {entry["key"] for entry in selected} == {"a-story", "b-story"}


def test_select_entries_duplicate_kinds_are_equivalent_to_one_value():
    """重复 kind 是退化但合法输入,集合语义下不改变结果。"""
    selected = _select_entries(_scope_entries(), Scope(kinds=["story", "STORY"]))
    assert {entry["key"] for entry in selected} == {"a-story", "b-story"}


def _prefix_entries():
    """返回覆盖键前缀取回语义的最小筛选夹具(键形与真实清单一致)。

    列表顺序即 ``_select_entries`` 的排序结果(段、组、键、角色),用例可直接比对。
    键里**不放** ``HighQuality``/``adult`` 一类质量层段,避免质量层筛选混进前缀语义。
    """
    return [
        {"key": "Assets/AssetBundles/Characters/ch_1001001/chara.png",
         "kind": "chara", "section": "characters", "group": "ch_1001001", "role": "texture"},
        {"key": "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/voice_a.m4a",
         "kind": "voice", "section": "sound", "group": "1001001", "role": "audio"},
        {"key": "Assets/AssetBundles/Sound/Voice/ImportChara/1001002/voice_b.m4a",
         "kind": "voice", "section": "sound", "group": "1001002", "role": "audio"},
        {"key": "Assets/AssetBundles/Stills/st_1001001/st_1001001.png",
         "kind": "chara", "section": "stills", "group": "st_1001001", "role": "texture"},
    ]


def test_scope_prefixes_default_is_empty_tuple():
    """``Scope`` 新增的 ``prefixes`` 缺省为空元组,既有位置参数写法不受影响。"""
    assert Scope().prefixes == ()
    assert Scope(["g1"], ["stills"], 1, "HighQuality", "general", ["story"]).prefixes == ()


def test_scope_keys_default_is_empty_tuple_and_does_not_narrow():
    assert Scope().keys == ()
    assert _select_entries(_scope_entries(), Scope(keys=())) == _select_entries(_scope_entries(), Scope())


def test_select_entries_keys_are_exact_union_and_deduplicate_repeated_filters():
    selected = _select_entries(_scope_entries(), Scope(keys=("a-story", "c-voice", "a-story")))
    assert [entry["key"] for entry in selected] == ["a-story", "c-voice"]
    assert _select_entries(_scope_entries(), Scope(keys=("a",))) == []


def test_select_entries_keys_intersect_with_kind_and_prefix():
    selected = _select_entries(
        _scope_entries(),
        Scope(keys=("a-story", "a-bg", "c-voice"), kinds=["story"], prefixes=("a-",)),
    )
    assert [entry["key"] for entry in selected] == ["a-story"]


def test_select_entries_keys_intersect_with_group_and_section_ranges():
    entries = _scope_entries()
    assert _select_entries(entries, Scope(groups=["g1"], keys=("b-story",))) == []
    assert _select_entries(entries, Scope(sections=["adventure"], keys=("b-story",))) == []
    assert [entry["key"] for entry in _select_entries(
        entries,
        Scope(groups=["g1"], sections=["stills"], keys=("a-story", "b-story")),
    )] == ["a-story", "b-story"]


def test_keys_make_scope_non_full():
    assert _is_full_scope(Scope(quality="all", layer="all"))
    assert not _is_full_scope(Scope(quality="all", layer="all", keys=("hmr_1",)))


@pytest.mark.parametrize("keys", [
    ["key"],
    "key",
    ("",),
    ("key", 1),
    None,
])
def test_scope_rejects_invalid_keys(keys):
    with pytest.raises(ValueError):
        Scope(keys=keys)


def test_select_entries_empty_prefixes_do_not_narrow():
    """空前缀列表不构成收窄,结果与不带前缀完全一致。"""
    assert [entry["key"] for entry in _select_entries(_prefix_entries(), Scope(prefixes=()))] == [
        entry["key"] for entry in _prefix_entries()
    ]
    assert _select_entries(_prefix_entries(), Scope(prefixes=())) == _select_entries(
        _prefix_entries(), Scope()
    )


def test_select_entries_single_prefix_selects_by_key_prefix():
    """单个前缀按键前缀命中(同一 id 的语音目录只选中该目录下的条目)。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(prefixes=("Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",)),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/voice_a.m4a"
    ]


def test_select_entries_prefixes_are_union():
    """多个前缀之间取并集,任一命中即入选。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(prefixes=(
            "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
            "Assets/AssetBundles/Stills/st_1001001/",
        )),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/voice_a.m4a",
        "Assets/AssetBundles/Stills/st_1001001/st_1001001.png",
    ]


def test_select_entries_duplicate_prefixes_are_equivalent_to_one_value():
    """重复前缀是退化但合法输入,集合语义下不改变结果。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(prefixes=("Assets/AssetBundles/Stills/", "Assets/AssetBundles/Stills/")),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Stills/st_1001001/st_1001001.png"
    ]


def test_select_entries_prefix_and_kind_are_and_narrowing():
    """前缀与 ``kinds`` 同时存在时按 AND 收窄(交集为空即空范围)。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(kinds=["voice"], prefixes=("Assets/AssetBundles/",)),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/voice_a.m4a",
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001002/voice_b.m4a",
    ]
    assert _select_entries(
        _prefix_entries(),
        Scope(kinds=["chara"], prefixes=("Assets/AssetBundles/Sound/",)),
    ) == []


def test_select_entries_prefix_and_section_are_and_narrowing():
    """前缀与 ``sections`` 同时存在时按 AND 收窄。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(sections=["sound"], prefixes=("Assets/AssetBundles/Sound/",)),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/voice_a.m4a",
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001002/voice_b.m4a",
    ]
    assert _select_entries(
        _prefix_entries(),
        Scope(sections=["stills"], prefixes=("Assets/AssetBundles/Sound/",)),
    ) == []


def test_select_entries_prefix_and_group_are_and_narrowing():
    """前缀与 ``groups`` 同时存在时按 AND 收窄。"""
    selected = _select_entries(
        _prefix_entries(),
        Scope(groups=["st_1001001"], prefixes=("Assets/AssetBundles/",)),
    )
    assert [entry["key"] for entry in selected] == [
        "Assets/AssetBundles/Stills/st_1001001/st_1001001.png"
    ]


def test_select_entries_prefix_with_no_hit_is_empty_scope_not_error():
    """前缀命中 0 条是空范围,不是错误(与 ``--kind`` 命中 0 条同一处置)。"""
    assert _select_entries(
        _prefix_entries(),
        Scope(prefixes=("Assets/AssetBundles/Sound/Voice/ImportChara/9999999/",)),
    ) == []


@pytest.mark.parametrize("prefixes", [
    ("Assets/AssetBundles/*/",),              # 不做 glob
    ("assets/assetbundles/sound/",),          # 不折叠大小写
    ("ImportChara/",),                        # 只认键首前缀,不认子串
])
def test_select_entries_prefix_is_literal_startswith(prefixes):
    """前缀按 ``str.startswith`` 字面判定:glob、大小写与子串都不算命中。"""
    assert _select_entries(_prefix_entries(), Scope(prefixes=prefixes)) == []


@pytest.mark.parametrize("prefixes", [
    ["Assets/AssetBundles/"],                 # 列表不是元组
    "Assets/AssetBundles/",                   # 单个字符串不是前缀元组
    ("",),                                    # 空串
    ("Assets/AssetBundles/", 1),              # 非字符串项
    ("Assets/AssetBundles/", None),
    None,
])
def test_scope_rejects_invalid_prefixes(prefixes):
    """``Scope.prefixes`` 的非法形状显式报错,不静默退化成全量。"""
    with pytest.raises(ValueError):
        Scope(prefixes=prefixes)


def test_collect_prefix_with_no_hit_yields_empty_generation(tmp_path):
    """前缀命中 0 条时整条流水线照常跑完:空代际、不抛异常、不联网取包。"""
    lib = tmp_path / "lib"
    collect(lib, "tskx", Scope(prefixes=("Assets/NoSuchPrefix/",)), "https://example.invalid/",
            tmp_path / "cache", _manifest_file(tmp_path), opener=Boom(),
            report_path=tmp_path / "coverage.json")
    m = manifest.read_manifest(lib)
    assert (m.games[0].entry_count, m.games[0].complete) == (0, False)


def test_collect_on_metadata_generation_publishes_real_generation(
    tmp_library_with_g0001, tmp_path
):
    """目录快照基底上跑窄范围采集：发布真实代际，旧条目合并，metadata 标记清除。"""
    lib = tmp_library_with_g0001
    doc = manifest.read_manifest(lib)
    doc.games[0].metadata = True
    manifest.write_manifest_atomic(lib, doc)

    index = collect(
        lib, "tskx", Scope(prefixes=("Assets/AssetBundles/Sprites/Chara/",)),
        "https://example.invalid/", tmp_path / "cache",
        _manifest_file(tmp_path, version="v2"), opener=Boom(),
        report_path=tmp_path / "coverage.json", allow_version_change=True,
    )

    m = manifest.read_manifest(lib)
    assert index.generation == "g0002"
    assert m.games[0].generation == "g0002"
    assert m.games[0].metadata is False
    assert m.games[0].entry_count == 1
    assert m.games[0].source_asset_version == "v2"


@pytest.mark.parametrize("kinds", [None, ("story",), [""], [1]])
def test_select_entries_rejects_invalid_kinds(kinds):
    """Scope.kinds 的非法形状显式报错,不静默退化成全量。"""
    with pytest.raises(ValueError):
        _select_entries(_scope_entries(), Scope(kinds=kinds))

def _manifest_file(tmp_path, version="v1", bundle="a59fd3ab5360513b101628067483d8b8.bundle",
                   key="Assets/AssetBundles/Stills/st_1001001/st_1001001.png",
                   role="texture", keys=None, depends_on=(), name="tskx.download.json"):
    """keys 可传 [(key, role)] 或 [(key, role, depends_on)];2 元组用外层 depends_on。"""
    triples = []
    for item in (keys if keys is not None else [(key, role)]):
        triples.append(tuple(item) if len(item) == 3 else (item[0], item[1], list(depends_on)))
    doc = {"schema": 1, "game": "tskx", "source_asset_version": version, "catalog_hash": "h",
           "entries": [{"key": k, "kind": "chara", "section": "stills", "group": "st_1001001",
                        "role": r, "tags": [],
                        "bundle_refs": [{"name": bundle, "url": "u", "bytes": 0, "sha256": ""}],
                        "depends_on": list(d)} for k, r, d in triples]}
    p = tmp_path / name
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p

def _strict_manifest(tmp_path, **kwargs):
    """构造严格源身份清单(带 source_mode 与 64 位 catalog_hash)。"""
    path = _manifest_file(tmp_path, **kwargs)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["source_mode"] = "official_cdn"
    doc["catalog_hash"] = "0" * 64
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _seed_generation(lib, version="v1"):
    d = lib / "generations" / "tskx" / "g0001"
    d.mkdir(parents=True)
    (d / "index.json").write_text(json.dumps({"schema": 1, "game": "tskx", "generation": "g0001",
                                              "source": {"asset_version": version, "catalog_hash": "h"},
                                              "entries": []}), encoding="utf-8")
    manifest.write_manifest_atomic(lib, __import__("core.library.schema", fromlist=["x"]).Manifest(
        1, "0.0.1", "t", [__import__("core.library.schema", fromlist=["x"]).ManifestGame(
            "tskx", "g0001", "generations/tskx/g0001", version, 0, True)]))


def _seed_flat_generation(lib, version="v1"):
    """现行布局:游戏根固定在 ``<lib>/<game>``,索引在 ``index/`` 下。"""
    game_dir = lib / "tskx"
    (game_dir / "index").mkdir(parents=True)
    (game_dir / "index" / "g0001.json").write_text(
        json.dumps({
            "schema": 1, "game": "tskx", "generation": "g0001",
            "source": {"asset_version": version, "catalog_hash": "h"},
            "entries": [],
        }),
        encoding="utf-8",
    )
    schema_module = __import__("core.library.schema", fromlist=["x"])
    manifest.write_manifest_atomic(
        lib,
        schema_module.Manifest(
            1, "0.0.1", "t",
            [schema_module.ManifestGame(
                "tskx", "g0001", "tskx", version, 0, True,
                index="tskx/index/g0001.json",
            )],
        ),
    )

def test_missing_index_raises(tmp_path):
    with pytest.raises(IndexMissing):
        collect(tmp_path, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                tmp_path / "cache", tmp_path / "missing.json", opener=Boom(),
                report_path=tmp_path / "coverage.json")

def test_cli_nonzero_on_missing_inputs(tmp_path):
    assert main(["verify", "--library", str(tmp_path), "--game", "tskx"]) != 0
    assert main(["collect", "--library", str(tmp_path), "--game", "tskx",
                 "--index", str(tmp_path / "missing.json")]) != 0

def test_drift_rejected_by_default(tmp_path):
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    with pytest.raises(AssetVersionDriftError):
        collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                tmp_path / "cache", _manifest_file(tmp_path, "v2"), opener=Boom(),
                report_path=tmp_path / "coverage.json")

def test_drift_allowed_creates_new_generation_and_keeps_old(tmp_path, cache_root):
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    idx = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                  cache_root / "bundle", _manifest_file(tmp_path, "v2"), allow_version_change=True,
                  report_path=tmp_path / "coverage.json")
    m = manifest.read_manifest(lib)
    assert idx.generation == "g0002" and m.games[0].generation == "g0002"
    assert idx.source.asset_version == "v2"
    old = json.loads((lib / "generations" / "tskx" / "g0001" / "index.json").read_text(encoding="utf-8"))
    assert old["source"]["asset_version"] == "v1"          # 旧代际未被改写

def test_missing_object_keeps_entry_incomplete_but_activates(tmp_path, cache_root):
    """包里不存在的占位对象:条目不完整、报告留痕,但本轮照常发布。"""
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():                               # 门控到**具体文件**,不是目录
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    report = tmp_path / "coverage.json"
    mf = _manifest_file(tmp_path, key="Assets/AssetBundles/Stills/st_1001001/nope.png")
    idx = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                  cache_root / "bundle", mf, opener=Boom(), report_path=report)
    by_key = {entry.key: entry for entry in idx.entries}
    assert by_key["Assets/AssetBundles/Stills/st_1001001/nope.png"].complete is False
    assert manifest.read_manifest(lib).games[0].generation == idx.generation
    cov = json.loads(report.read_text(encoding="utf-8"))
    assert any("nope.png" in line for line in cov["export_failures"])
    assert "Assets/AssetBundles/Stills/st_1001001/nope.png" in cov["not_playable"]


def test_depends_on_is_kept_in_full_and_drives_complete(tmp_path, cache_root):
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    mf = _manifest_file(tmp_path, depends_on=["Assets/AssetBundles/Stills/st_9999999/x.png"])
    g = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                cache_root / "bundle", mf, report_path=tmp_path / "r.json")
    e = next(item for item in g.entries if item.key == "Assets/AssetBundles/Stills/st_1001001/st_1001001.png")
    assert e.depends_on == ["Assets/AssetBundles/Stills/st_9999999/x.png"]   # 原样保留,未被裁剪
    assert e.complete is False                                              # 依赖缺失 -> 不可播
    r = verify_generation(lib, "tskx", g.generation)
    assert r.ok and any("不可播" in w for w in r.warnings)

def test_dependency_becomes_satisfied_after_second_shard(tmp_path, cache_root):
    # fixture 的完整形态:第一片 A 引用缺失的 B -> complete=false;
    # 第二片补上 B -> 依赖补齐后 A.complete=true,且代际 complete=true
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    A = "Assets/AssetBundles/Stills/st_1001001/st_1001001.png"
    B = "Assets/AssetBundles/Stills/st_1001001/st_1001001.skel.bytes"

    g1 = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                 cache_root / "bundle",
                 _manifest_file(tmp_path, keys=[(A, "texture", [B])], name="s1.json"),
                 report_path=tmp_path / "r1.json")
    assert {e.key: e for e in g1.entries}[A].complete is False          # 依赖缺失 -> 不可播

    g2 = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                 cache_root / "bundle",
                 _manifest_file(tmp_path, keys=[(A, "texture", [B]), (B, "skel", [])], name="s2.json"),
                 report_path=tmp_path / "r2.json")
    by_key = {e.key: e for e in g2.entries}
    assert by_key[A].depends_on == [B]                                  # 依赖未被裁剪
    assert by_key[A].complete is True and by_key[B].complete is True    # 依赖补齐 -> 可播
    assert manifest.read_manifest(lib).games[0].complete is True
    assert verify_generation(lib, "tskx", "g0002").ok

def test_merge_refuses_when_current_generation_is_corrupt(tmp_path, cache_root):
    # 落实审查意见 B:合并前必须先验旧文件,否则篡改内容会被"合法化"写进新代际
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    g1 = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                 cache_root / "bundle", _manifest_file(tmp_path, name="m1.json"),
                 report_path=tmp_path / "r1.json")
    f = next(item for item in g1.entries if "viewer-ext" not in item.tags).files[0]
    (lib / "tskx" / f.path).write_bytes(b"tampered")
    with pytest.raises(CorruptGenerationError):
        collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                cache_root / "bundle", _manifest_file(tmp_path, name="m2.json"),
                report_path=tmp_path / "r2.json")
    assert manifest.read_manifest(lib).games[0].generation == "g0001"   # 指针未动
    assert not (lib / "tskx" / "index" / "g0002.json").exists()        # 没有留下新索引


def test_tolerate_missing_drops_dead_old_entries_and_recovers(
    tmp_path, cache_root, tmp_library_with_g0001
):
    """旧索引指向的文件已不在:容忍模式裁掉该记录并重新导出,不整批失败。"""
    bundle = cache_root / "bundle" / KNOWN_BUNDLE
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    index_path = tmp_library_with_g0001 / "tskx" / "index" / "g0001.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    relative = index["entries"][0]["files"][0]["path"]
    (tmp_library_with_g0001 / "tskx" / relative).unlink()

    with pytest.raises(CorruptGenerationError):
        collect(
            tmp_library_with_g0001, "tskx", Scope(groups=[KNOWN_GROUP]), "https://example.invalid/",
            cache_root / "bundle", _manifest_file(tmp_path, name="m1.json"),
            report_path=tmp_path / "r1.json",
        )
    generation = collect(
        tmp_library_with_g0001, "tskx", Scope(groups=[KNOWN_GROUP]), "https://example.invalid/",
        cache_root / "bundle", _manifest_file(tmp_path, name="m2.json"),
        report_path=tmp_path / "r2.json", tolerate_missing=True,
    )
    assert generation.generation == "g0002"
    assert verify_generation(tmp_library_with_g0001, "tskx", "g0002").ok


def test_tolerate_missing_rejects_failures_that_do_not_match_index(
    tmp_path, tmp_library_with_g0001, monkeypatch
):
    """校验报告里的缺文件记录对不上索引时不能裁剪:仍是坏索引,必须拒绝。"""

    def fake_verify(*_args, **_kwargs):
        return VerifyReport(
            ok=False, checked=0,
            failures=["缺文件:条目 not-in-index -> assets/nope.png"], warnings=[],
        )

    monkeypatch.setattr("collector.pipeline.run.verify_generation", fake_verify)
    with pytest.raises(CorruptGenerationError):
        collect(
            tmp_library_with_g0001, "tskx", Scope(groups=[KNOWN_GROUP]), "https://example.invalid/",
            tmp_path / "cache", _manifest_file(tmp_path), report_path=tmp_path / "r.json",
            tolerate_missing=True,
        )


def test_merge_failure_message_is_bounded(tmp_path, tmp_library_with_g0001, monkeypatch):
    """旧代际缺上百个文件时,异常只带摘要,不把完整清单写进内存与 stderr。"""
    failures = [f"缺文件:条目 {index} -> assets/{index}.png" for index in range(500)]

    def fake_verify(*_args, **_kwargs):
        return VerifyReport(ok=False, checked=0, failures=failures, warnings=[])

    monkeypatch.setattr("collector.pipeline.run.verify_generation", fake_verify)
    with pytest.raises(CorruptGenerationError) as info:
        collect(
            tmp_library_with_g0001,
            "tskx",
            Scope(groups=[KNOWN_GROUP]),
            "https://example.invalid/",
            tmp_path / "cache",
            _manifest_file(tmp_path),
            report_path=tmp_path / "report.json",
        )
    message = str(info.value)
    assert "缺文件:条目 0" in message
    assert "另有 492 条" in message
    assert "共 500 条" in message
    assert len(message) < 3000


def test_empty_scope_yields_not_complete_generation(tmp_path):
    """`--limit -1`(空范围)不得产出一个被标成"完整"的空代际。"""
    lib = tmp_path / "lib"
    collect(lib, "tskx", Scope(limit=-1), "https://example.invalid/",
            tmp_path / "cache", _manifest_file(tmp_path), opener=Boom(),
            report_path=tmp_path / "coverage.json")
    m = manifest.read_manifest(lib)
    assert (m.games[0].entry_count, m.games[0].complete) == (0, False)


def test_collect_cache_gated_end_to_end(tmp_path, cache_root):
    bundle = cache_root / "bundle" / "a59fd3ab5360513b101628067483d8b8.bundle"
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    idx = collect(lib, "tskx", Scope(groups=["st_1001001"]), "https://example.invalid/",
                  cache_root / "bundle", _manifest_file(tmp_path),
                  report_path=tmp_path / "coverage.json")
    assert manifest.read_manifest(lib).games[0].generation == idx.generation
    assert verify_generation(lib, "tskx", idx.generation).ok
    assert not (lib / ".staging").exists()
    assert idx.entries[0].source_bundles[0]["name"].startswith("a59fd3ab")   # 回填生效


def test_derived_entries_merge_by_key_but_asset_roles_remain_distinct(tmp_library):
    """给定同键不同角色旧条目，派生仅保留最后一个而素材保留两者；无返回，失败抛断言；O(N)。"""
    entries = [
        IndexEntry(key, "other", "g", tags, [LibraryFile(path, role, 0, "0" * 64)], [], [], True, {})
        for key, tags, path, role in (
            ("viewer-ext/tskx-ui.json", ["viewer-ext"], "viewer-ext/tskx-ui.json", "text"),
            ("viewer-ext/tskx-ui.json", ["viewer-ext"], "viewer-ext/tskx-ui.json", "custom-role"),
            ("asset", [], "assets/other/a/x.txt", "text"),
            ("asset", [], "assets/other/a/x.png", "texture"),
        )
    ]
    merged = _assemble_entries([], ExportResult(), GenerationWriter(tmp_library, "tskx", "g0001"), entries)
    derived = [entry for entry in merged if "viewer-ext" in entry.tags]
    assert len(derived) == 1 and derived[0].files[0].role == "custom-role"
    assert {entry.files[0].role for entry in merged if entry.key == "asset"} == {"text", "texture"}


def _companion_selected(key):
    """构造一条只声明 texture 角色的计划条目。"""
    return [{
        "key": key, "kind": "charastand", "group": "CharaStand", "role": "texture",
        "tags": [], "bundle_refs": [], "depends_on": [], "closure_issues": [],
    }]


def test_assemble_entries_attaches_companion_roles_to_the_planned_entry(tmp_library):
    """模块为同一键多导出的分层图并入主条目，不产生第二个同键条目。"""
    key = "Assets/Project/LazyAssets/CharaStand/CharaStand100100100G.prefab"
    writer = GenerationWriter(tmp_library, "dotabyss", "g0001")
    exports = ExportResult(files=[
        (key, "texture", "CharaStand100100100G.png", b"composite"),
        (key, "image", "Body.png", b"body"),
        (key, "image", "FaceContent_Normal.png", b"face"),
    ])

    entries = _assemble_entries(_companion_selected(key), exports, writer, [])

    assert len(entries) == 1
    entry = entries[0]
    assert entry.complete is True
    assert [file.role for file in entry.files] == ["texture", "image", "image"]
    assert entry.files[0].path.endswith("CharaStand100100100G.png")
    assert all((writer.staging_dir / file.path).is_file() for file in entry.files)


def test_assemble_entries_keeps_streamed_companion_files(tmp_library):
    """流式采集的附加文件（prewritten）同样并入主条目。"""
    key = "Assets/Project/LazyAssets/CharaStand/CharaStand100100100G.prefab"
    writer = GenerationWriter(tmp_library, "dotabyss", "g0001")
    texture = writer.add_file("charastand", "texture", "CharaStand100100100G.png", b"composite")
    body = writer.add_file("charastand", "image", "Body.png", b"body")

    entries = _assemble_entries(
        _companion_selected(key), ExportResult(), writer, [],
        prewritten_files={(key, "texture"): [texture], (key, "image"): [body]},
    )

    assert len(entries) == 1
    assert [file.role for file in entries[0].files] == ["texture", "image"]
    assert entries[0].complete is True


def test_streaming_export_parallelism_preserves_serial_output_order(tmp_path, monkeypatch):
    """导出 worker 可并行，但 writer、索引输入顺序与进度仍由调用线程确定。"""
    import collector.pipeline.download as pipeline_download
    import collector.pipeline.export as pipeline_export

    entries = [
        {"key": f"Assets/{name}.ogg", "kind": "voice", "role": "audio",
         "bundle_refs": [{"name": name}]}
        for name in ("a", "b", "c", "d")
    ]
    bundles = {name: {"name": name} for name in ("a", "b", "c", "d")}
    active = 0
    max_active = 0
    active_lock = threading.Lock()
    monkeypatch.setattr(
        pipeline_download,
        "_fetch_bundle_bytes",
        lambda _module, _cdn, name, *_args: name.encode(),
    )

    def export(_module, raw, batch):
        nonlocal active, max_active
        with active_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        key = batch[0]["key"]
        with active_lock:
            active -= 1
        return ExportResult(files=[(key, "audio", raw.decode() + ".ogg", raw)])

    monkeypatch.setattr(pipeline_export, "_export_batch", export)
    caller_thread = threading.get_ident()

    def run(workers, generation):
        writer = GenerationWriter(tmp_path / generation, "tskx", "g0001")
        writes = []
        original_add_file = writer.add_file

        def add_file(*args):
            writes.append(threading.get_ident())
            return original_add_file(*args)

        writer.add_file = add_file
        progress = []
        result, prewritten = _export_selected_streaming(
            entries, bundles, object(), writer, "", tmp_path, None,
            SourceRef("1", "test"), on_progress=lambda *event: progress.append(event),
            export_workers=workers,
        )
        return ([file.path for files in prewritten.values() for file in files],
                writes, progress, result)

    serial_paths, _, serial_progress, _ = run(1, "serial")
    parallel_paths, write_threads, parallel_progress, result = run(3, "parallel")

    assert max_active >= 2
    assert write_threads == [caller_thread] * len(entries)
    assert parallel_paths == serial_paths
    assert [event[0].done for event in parallel_progress] == [
        event[0].done for event in serial_progress
    ]
    assert parallel_progress == serial_progress
    assert result.failures == []


def test_assemble_replaces_fileless_old_entry_instead_of_duplicating(tmp_library):
    """同键的无文件旧条目被重新选中的条目替换，不产生重复 key。"""
    writer = GenerationWriter(tmp_library, "tskx", "g0001")
    key = "Assets/Fonts/FOT-RodinNTLGPro-B SDF 000000.mat"
    old = [IndexEntry(key, "font", "FOT-RodinNTLGPro-B SDF", [], [], [], [], False, {})]
    selected = [{"key": key, "kind": "font", "section": "fonts", "group": "FOT-RodinNTLGPro-B SDF",
                 "role": "data", "tags": [], "bundle_refs": [], "depends_on": []}]
    entries = _assemble_entries(selected, ExportResult(not_exportable=[key]), writer, old)
    assert [entry.key for entry in entries] == [key]
    assert entries[0].kind == "font" and entries[0].files == []
    _ensure_unique_keys(entries)


def test_assemble_replaces_fileless_old_entry_when_reexport_has_files(tmp_library):
    """同键旧条目无文件、本次导出有了文件时仍只保留一条（真实案例：DotNovelBgGrab 空文档）。"""
    writer = GenerationWriter(tmp_library, "dotabyss", "g0001")
    key = "Assets/Project/LazyAssets/General/Effects/Novel/DotNovelBgGrab/Prefabs/DotNovelBgGrab.prefab"
    old = [IndexEntry(key, "effect", "DotNovelBgGrab", [], [], [], [], False, {})]
    selected = [{"key": key, "kind": "effect", "section": "effect-novel", "group": "DotNovelBgGrab",
                 "role": "effect", "tags": [], "bundle_refs": [], "depends_on": [], "closure_issues": []}]
    exports = ExportResult(files=[(key, "effect", "DotNovelBgGrab.json", b"{}")])

    entries = _assemble_entries(selected, exports, writer, old)

    assert [entry.key for entry in entries] == [key]
    assert [file.role for file in entries[0].files] == ["effect"]
    _ensure_unique_keys(entries)


def test_ensure_unique_keys_rejects_same_key_twice():
    """同 key 两条会被显式拒绝，而不是发布一个观看层打不开的代际。"""
    first = IndexEntry("Assets/a.png", "chara", "a", [], [], [], [], False, {})
    second = IndexEntry("Assets/a.png", "bg", "a", [], [], [], [], False, {})
    with pytest.raises(DuplicateKeys):
        _ensure_unique_keys([first, second])


def _download_doc(*refs):
    """构造带若干 bundle 引用的最小下载清单。"""
    return {
        "schema": 1,
        "game": "tskx",
        "entries": [
            {"key": f"Assets/{name}.ogg", "kind": "voice", "bundle_refs": [
                {"name": name, "url": "u", "bytes": 0, "sha256": ""},
            ]}
            for name in refs
        ],
    }


def test_merge_bundle_measurements_fills_only_missing_digests():
    """重建清单时继承旧实测摘要,不覆盖新清单已有值,也不补非法值。"""
    previous = _download_doc("a", "b")
    previous["entries"][0]["bundle_refs"][0].update(bytes=11, sha256="a" * 64)
    previous["entries"][1]["bundle_refs"][0].update(bytes=22, sha256="b" * 64)
    document = _download_doc("a", "b", "c")
    document["entries"][1]["bundle_refs"][0].update(bytes=99, sha256="c" * 64)

    filled = merge_bundle_measurements(previous, document)

    assert filled == 1
    assert document["entries"][0]["bundle_refs"][0]["sha256"] == "a" * 64
    assert document["entries"][1]["bundle_refs"][0]["sha256"] == "c" * 64
    assert document["entries"][2]["bundle_refs"][0]["sha256"] == ""


def test_merge_bundle_measurements_ignores_invalid_previous_values():
    """摘要长度不对的值不能当成实测值；有摘要没有字节数时只继承摘要。"""
    previous = _download_doc("a", "b")
    previous["entries"][0]["bundle_refs"][0].update(bytes=0, sha256="a" * 64)
    previous["entries"][1]["bundle_refs"][0].update(bytes=22, sha256="short")
    document = _download_doc("a", "b")

    assert merge_bundle_measurements(previous, document) == 1
    refs = [entry["bundle_refs"][0] for entry in document["entries"]]
    assert (refs[0]["bytes"], refs[0]["sha256"]) == (0, "a" * 64)
    assert refs[1]["sha256"] == ""


def test_merge_bundle_measurements_marks_inherited_digests():
    """跨版本补入的摘要要带标记,下载阶段据此接受官方重发的新哈希。"""
    previous = _download_doc("a")
    previous["entries"][0]["bundle_refs"][0].update(bytes=11, sha256="a" * 64)
    document = _download_doc("a")

    assert merge_bundle_measurements(previous, document, mark_inherited=True) == 1
    ref = document["entries"][0]["bundle_refs"][0]
    assert ref["sha256"] == "a" * 64
    assert ref["sha256Inherited"] is True


def test_merge_index_measurements_marks_inherited_digests():
    """索引补摘要同样带继承标记。"""
    index_document = {
        "entries": [{"source_bundles": [{"name": "a", "sha256": "a" * 64}]}]
    }
    document = _download_doc("a")

    assert merge_index_measurements(index_document, document, mark_inherited=True) == 1
    ref = document["entries"][0]["bundle_refs"][0]
    assert ref["sha256"] == "a" * 64
    assert ref["sha256Inherited"] is True


def test_write_back_bundle_refs_clears_inherited_mark(tmp_path):
    """实测哈希回写后不再是继承值。"""
    path = tmp_path / "tskx.download.json"
    doc = _download_doc("a")
    doc["entries"][0]["bundle_refs"][0].update(sha256="a" * 64, sha256Inherited=True)
    atomic_write_json(path, doc)

    _write_back_bundle_refs(doc, {"a": (11, "b" * 64)}, path)

    assert doc["entries"][0]["bundle_refs"][0]["sha256"] == "b" * 64
    assert "sha256Inherited" not in doc["entries"][0]["bundle_refs"][0]


def test_fetch_bundle_drops_inherited_expected_hash(monkeypatch, tmp_path):
    """继承摘要不能当作官方承诺;取包时按结构校验并接受实测哈希。"""
    captured = {}

    def fake_fetch(cdn, name, cache_dir, opener=None, expected_sha256=None, **kwargs):
        captured["expected"] = expected_sha256
        return b"UnityFS-bytes"

    monkeypatch.setattr("collector.pipeline.download.fetch_bundle", fake_fetch)
    ref = {"name": "a.bundle", "sha256": "a" * 64, "sha256Inherited": True}

    raw = _fetch_bundle_bytes(
        None, "https://cdn.invalid/", "a.bundle", ref, tmp_path, None, SourceRef("v2", "h2")
    )

    assert raw == b"UnityFS-bytes"
    assert captured["expected"] is None


def test_reusable_entries_accepts_inherited_digest(tmp_path):
    """继承摘要与旧索引同名同摘要时条目可整条复用。"""
    target = tmp_path / "assets" / "a.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    old_entry = IndexEntry(
        "k", "chara", "g", [], [LibraryFile("assets/a.png", "texture", 1, "h")],
        [{"name": "a.bundle", "sha256": "a" * 64}], [], True, {},
    )
    old_index = GenerationIndex(1, "tskx", "g0001", SourceRef("v1", "h1"), [old_entry])
    selected = [{
        "key": "k", "role": "texture", "kind": "chara", "closure_issues": [],
        "bundle_refs": [
            {"name": "a.bundle", "sha256": "a" * 64, "sha256Inherited": True}
        ],
    }]

    assert "k" in _reusable_entries(tmp_path, old_index, selected)


def test_write_back_bundle_refs_is_atomic_and_leaves_no_temp_file(tmp_path):
    """回填只改自己测到的包,磁盘上始终是一份完整 JSON,不留临时文件。"""
    path = tmp_path / "tskx.download.json"
    doc = _download_doc("a", "b")
    atomic_write_json(path, doc)

    _write_back_bundle_refs(doc, {"a": (11, "aa")}, path)

    written = json.loads(path.read_text(encoding="utf-8"))
    refs = {ref["name"]: (ref["bytes"], ref["sha256"]) for ref in written["entries"][0]["bundle_refs"]}
    refs.update({ref["name"]: (ref["bytes"], ref["sha256"]) for ref in written["entries"][1]["bundle_refs"]})
    assert refs == {"a": (11, "aa"), "b": (0, "")}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tskx.download.json"]


def test_write_back_bundle_refs_keeps_values_written_by_another_task(tmp_path):
    """另一个任务先回填过的包不能被本任务手里的旧快照覆盖。"""
    path = tmp_path / "tskx.download.json"
    stale = _download_doc("a", "b")
    atomic_write_json(path, stale)
    # 另一个任务已把 b 的值写进磁盘。
    other = _download_doc("a", "b")
    other["entries"][1]["bundle_refs"][0]["bytes"] = 22
    other["entries"][1]["bundle_refs"][0]["sha256"] = "bb"
    atomic_write_json(path, other)

    _write_back_bundle_refs(stale, {"a": (11, "aa")}, path)

    written = json.loads(path.read_text(encoding="utf-8"))
    got = {}
    for entry in written["entries"]:
        for ref in entry["bundle_refs"]:
            got[ref["name"]] = (ref["bytes"], ref["sha256"])
    assert got == {"a": (11, "aa"), "b": (22, "bb")}


def test_write_back_bundle_refs_repairs_appended_corrupt_index(tmp_path):
    """清单被并发写坏(两份文档拼接)时,用本任务手里的对象重写成一份合法 JSON。"""
    path = tmp_path / "tskx.download.json"
    doc = _download_doc("a")
    atomic_write_json(path, doc)
    path.write_text(path.read_text(encoding="utf-8") + '[]\n    },\n    {\n', encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        json.loads(path.read_text(encoding="utf-8"))

    _write_back_bundle_refs(doc, {"a": (7, "cc")}, path)

    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["entries"][0]["bundle_refs"][0]["bytes"] == 7
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tskx.download.json"]


def testatomic_write_json_cleans_temp_file_on_failure(tmp_path):
    """目标目录不存在时显式报错,不留半截临时文件。"""
    missing = tmp_path / "nope" / "x.json"
    with pytest.raises(OSError):
        atomic_write_json(missing, {"entries": []})
    assert not missing.parent.exists()


def test_view_overlay_merges_files_for_same_key(tmp_path):
    """同一条目分两次下载时按文件路径合并,不把先前的角色覆盖掉。"""
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    first = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [], [LibraryFile("assets/chara/aa/a.png", "texture", 1, "a")],
        [], [], True, {}, [],
    )
    second = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [], [LibraryFile("assets/chara/bb/b.png", "texture", 2, "b")],
        [], [], True, {}, [],
    )
    _write_view_overlay(lib, "tskx", "g0001", [first])
    _write_view_overlay(lib, "tskx", "g0001", [second])

    rows = _read_view_overlay(_view_overlay_path(lib, "tskx"), "tskx", "g0001")
    assert [item["path"] for item in rows[KNOWN_KEY]["files"]] == [
        "assets/chara/aa/a.png",
        "assets/chara/bb/b.png",
    ]


def test_view_overlay_retargets_only_matching_generation(tmp_path):
    """普通增量任务发布新代际后把清单跟过去,代际不符时不动。"""
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    entry = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [], [LibraryFile("assets/chara/aa/a.png", "texture", 1, "a")],
        [], [], True, {}, [],
    )
    _write_view_overlay(lib, "tskx", "g0001", [entry])

    _retarget_view_overlay(lib, "tskx", "g0001", "g0002")
    assert _read_view_overlay(_view_overlay_path(lib, "tskx"), "tskx", "g0002")
    _retarget_view_overlay(lib, "tskx", "g0001", "g0003")
    assert _read_view_overlay(_view_overlay_path(lib, "tskx"), "tskx", "g0002")


def test_source_change_incremental_keeps_view_overlay(tmp_path):
    """升版但沿用旧条目的增量发布保留增量清单并改写代际号。"""
    lib = tmp_path / "lib"
    _seed_flat_generation(lib, "v1")
    entry = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [], [LibraryFile("assets/chara/aa/a.png", "texture", 1, "a")],
        [], [], True, {}, [],
    )
    patch = {"stories": [{"key": "s1", "playable": True}]}
    _write_view_overlay(lib, "tskx", "g0001", [entry], catalog=patch)
    module = SimpleNamespace(
        classify=lambda key: None,
        require_complete_source_identity=True,
        full_rebuild_on_source_change=False,
    )

    index = collect(
        lib, "tskx", Scope(prefixes=("Assets/NoSuchPrefix/",)),
        "https://example.invalid/", tmp_path / "cache",
        _strict_manifest(tmp_path, version="v2"), opener=Boom(),
        report_path=tmp_path / "coverage.json", allow_version_change=True,
        module=module,
    )

    assert index.generation == "g0002"
    document = json.loads(_view_overlay_path(lib, "tskx").read_text(encoding="utf-8"))
    assert document["generation"] == "g0002"
    assert [row["key"] for row in document["entries"]] == [KNOWN_KEY]
    assert document["catalog"] == patch


def test_full_scope_collect_drops_view_overlay(tmp_path):
    """全范围采集会把条目收进基础索引,旧的增量清单随之丢弃。"""
    lib = tmp_path / "lib"
    _seed_flat_generation(lib, "v1")
    entry = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [], [LibraryFile("assets/chara/aa/a.png", "texture", 1, "a")],
        [], [], True, {}, [],
    )
    _write_view_overlay(lib, "tskx", "g0001", [entry])
    module = SimpleNamespace(
        classify=lambda key: None,
        require_complete_source_identity=True,
        full_rebuild_on_source_change=False,
    )

    index = collect(
        lib, "tskx", Scope(quality="all", layer="all"),
        "https://example.invalid/", tmp_path / "cache",
        _strict_manifest(tmp_path, version="v2", keys=[]), opener=Boom(),
        report_path=tmp_path / "coverage.json", allow_version_change=True,
        module=module,
    )

    assert index.generation == "g0002"
    assert not _view_overlay_path(lib, "tskx").exists()


def test_overlay_collect_requires_active_generation(tmp_path, offline_deps):
    """没有活动代际时不能走增量观看下载,避免只写半份清单。"""
    with pytest.raises(ValueError):
        collect(
            tmp_path / "lib", "tskx", Scope(groups=[KNOWN_GROUP]),
            "https://example.invalid/", overlay=True, **offline_deps,
        )


def test_overlay_collect_writes_manifest_without_new_generation(tmp_path, offline_deps, cache_root):
    """按需下载只追加观看清单,不发布新代际、不重建整库索引。"""
    bundle = cache_root / "bundle" / KNOWN_BUNDLE
    if not bundle.is_file():
        pytest.skip("未缓存 stills bundle")
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    before = manifest.read_manifest(lib).games[0].generation

    active = collect(
        lib, "tskx", Scope(groups=[KNOWN_GROUP]),
        "https://example.invalid/", overlay=True, **offline_deps,
    )

    assert active.generation == before
    assert manifest.read_manifest(lib).games[0].generation == before
    assert not (lib / "generations" / "tskx" / "g0002").exists()

    overlay = json.loads(
        _view_overlay_path(lib, "tskx").read_text(encoding="utf-8")
    )
    assert overlay["schema"] == 1
    assert overlay["game"] == "tskx"
    assert overlay["generation"] == before
    row = next(item for item in overlay["entries"] if item["key"] == KNOWN_KEY)
    assert row["files"], "增量条目必须带真实文件"
    assert row["files"][0]["path"].startswith("assets/")


def test_view_overlay_keeps_catalog_patch(tmp_path):
    """目录补丁随增量清单保存；后续只追加条目时不把补丁丢掉。"""
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    entry = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [],
        [LibraryFile("assets/chara/aa/a.png", "texture", 1, "a")],
        [], [], True, {}, [],
    )
    second = IndexEntry(
        KNOWN_KEY, "chara", KNOWN_GROUP, [],
        [LibraryFile("assets/chara/bb/b.png", "texture", 2, "b")],
        [], [], True, {}, [],
    )
    patch = {"stories": [{"key": "s1", "playable": True, "program_path": "stories/s1.json"}]}

    _write_view_overlay(lib, "tskx", "g0001", [entry], catalog=patch)
    _write_view_overlay(lib, "tskx", "g0001", [second])

    document = json.loads(
        _view_overlay_path(lib, "tskx").read_text(encoding="utf-8")
    )
    assert document["catalog"] == patch
    assert [item["path"] for item in document["entries"][0]["files"]] == [
        "assets/chara/aa/a.png",
        "assets/chara/bb/b.png",
    ]


def test_publish_overlay_patch_replaces_fixed_path_artifacts(tmp_path):
    """产物标 replace 时原地刷新固定路径，目录与剧情继续引用同一路径。"""
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    fixed = lib / "tskx" / "derived" / "portraits" / "fixed.json"
    fixed.parent.mkdir(parents=True)
    fixed.write_bytes(b'{"old":true}')
    previous = GenerationIndex(
        1, "tskx", "g0001", SourceRef("v1", "h"), [],
    )
    writer = GenerationWriter(lib, "tskx", "g0002")
    selected = [{"key": "s1", "kind": "story", "section": "story-script"}]

    class Module:
        @staticmethod
        def classify(key):
            return None

        @staticmethod
        def build_overlay_artifacts(index, generation_root, *, chapters=None,
                                    previous_index=None):
            return {
                "files": {
                    "derived/portraits/fixed.json": {
                        "data": b'{"old":false}',
                        "replace": True,
                    },
                },
            }

    count = publish_overlay_patch(
        lib, "tskx", previous, selected, [], ExportResult(), writer, {}, Module(),
    )

    assert count == 1
    assert fixed.read_bytes() == b'{"old":false}'
    document = json.loads(
        _view_overlay_path(lib, "tskx").read_text(encoding="utf-8")
    )
    assert document["entries"][0]["files"][0]["path"] == "derived/portraits/fixed.json"


def test_publish_overlay_patch_uses_module_artifacts(tmp_path):
    """模块声明 overlay 产物时同时写文件与目录补丁,不发布新代际。"""
    lib = tmp_path / "lib"
    _seed_generation(lib, "v1")
    previous = GenerationIndex(
        1, "tskx", "g0001", SourceRef("v1", "h"), [],
    )
    writer = GenerationWriter(lib, "tskx", "g0002")
    selected = [{"key": "s1", "kind": "story", "section": "story-script"}]

    class Module:
        @staticmethod
        def classify(key):
            return None

        @staticmethod
        def build_overlay_artifacts(
            index, generation_root, *, previous_index=None, chapters=None,
            previous_catalog=None,
        ):
            assert chapters == ["s1"]
            assert previous_catalog is None
            return {
                "files": {
                    "derived/stories/s1.json": {
                        "data": b'{"story_key":"s1"}',
                        "tags": ["story-program"],
                        "ext": {"chapter": "s1"},
                    },
                },
                "catalog": {"stories": [{"key": "s1", "playable": True}]},
            }

    count = publish_overlay_patch(
        lib, "tskx", previous, selected, [], ExportResult(), writer, {}, Module(),
    )

    assert count == 1
    assert (lib / "tskx" / "derived" / "stories" / "s1.json").is_file()
    document = json.loads(
        _view_overlay_path(lib, "tskx").read_text(encoding="utf-8")
    )
    assert document["generation"] == "g0001"
    assert document["catalog"] == {"stories": [{"key": "s1", "playable": True}]}
    assert document["entries"][0]["files"][0]["path"] == "derived/stories/s1.json"
