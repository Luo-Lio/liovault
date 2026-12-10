"""观看层分片用例。

覆盖:条目瘦身保留/丢弃哪些字段、未知 kind 归入 other、按 kind 分组与分片清单的
计数、紧凑序列化与路径前缀、分片清单的容错读取(坏 JSON/错版本/缺字段)、
清单里的非法分片声明被过滤、条目总数口径。

分片是喂给浏览器的,所以这里对"路径能不能拼成 URL"格外较真:反斜杠、冒号、
``..`` 一律拒绝,否则前端 `entryUrl` 会拼出越界地址。
"""

import json

import pytest

from core.library import schema
from core.library.view_index import (
    FALLBACK_KIND,
    MANIFEST_NAME,
    SCHEMA,
    VIEW_DIR,
    ViewIndexError,
    build_shards,
    encode_shards,
    read_shard_manifest,
    safe_kind,
    shard_files,
    slim_entry,
    total_entries,
)


def _file(path: str, role: str = "texture") -> schema.LibraryFile:
    """造一个索引文件记录(sha256 用占位值,分片里不该带它)。

    Args:
        path: 相对代际根的路径。
        role: 文件角色。

    Returns:
        schema.LibraryFile: 文件记录。
    """
    return schema.LibraryFile(path, role, 12, "a" * 64)


def _entry(key: str, kind: str = "chara", files=(), tags=(), group: str = "grp") -> dict:
    """造一条索引条目(字段与 ``index.json`` 里的一致)。

    Args:
        key: 条目 key。
        kind: 内容类别。
        files: ``LibraryFile`` 列表。
        tags: 标签列表。
        group: 资源组。

    Returns:
        dict: 条目字典。
    """
    return {
        "key": key,
        "kind": kind,
        "group": group,
        "tags": list(tags),
        "files": [file.to_dict() if hasattr(file, "to_dict") else file for file in files],
        "source_bundles": [{"name": "a.bundle", "sha256": "b" * 64}],
        "depends_on": ["other/key.png"],
        "complete": True,
        "ext": {},
        "closure_issues": [],
    }


# --- 条目瘦身 ---------------------------------------------------------------


@pytest.mark.parametrize("kind", ["chara", "voice", "story", "other"])
def test_safe_kind_keeps_known_kinds(kind):
    """schema 里声明过的类别原样保留(未知类别见下一例)。"""
    assert safe_kind(kind) == kind


@pytest.mark.parametrize("kind", ["native-ui", "weird", "", None, 3, ["chara"]])
def test_safe_kind_falls_back_for_unknown(kind):
    """不认识的类别一律归 other:它要拼进文件名,不能让它决定文件名。"""
    assert safe_kind(kind) == FALLBACK_KIND


def test_slim_entry_keeps_only_what_the_viewer_reads():
    """观看层不读 sha256 / 源包 / 依赖,分片里一律不带。"""
    entry = _entry("Assets/Res/chara.png", files=[_file("assets/chara/ab/chara.png")], tags=["t"])
    slim = slim_entry(entry)

    assert slim == {
        "key": "Assets/Res/chara.png",
        "kind": "chara",
        "group": "grp",
        "tags": ["t"],
        "files": [{"role": "texture", "path": "assets/chara/ab/chara.png"}],
    }
    # 瘦身必须真的变小:这几项是 101 MB 里的大头。
    for dropped in ("source_bundles", "depends_on", "complete", "ext", "closure_issues"):
        assert dropped not in slim
    assert "sha256" not in slim["files"][0]
    assert "bytes" not in slim["files"][0]


def test_slim_entry_accepts_index_entry_objects():
    """允许直接传 IndexEntry,采集流水线不必先转字典。"""
    entry = schema.IndexEntry(
        "k", "chara", "g", ["tag"], [_file("assets/x/ab/x.png")], [], [], True, {}
    )
    shared = slim_entry(entry)
    assert shared["key"] == "k"
    assert shared["files"] == [{"role": "texture", "path": "assets/x/ab/x.png"}]


def test_slim_entry_reads_index_entry_fields_without_asdict(monkeypatch):
    """分片逐条瘦身直接读属性，避免每代对全量索引做深拷贝。"""
    entry = schema.IndexEntry(
        "k", "chara", "g", ["tag"], [_file("assets/x/ab/x.png")], [], [], True, {}
    )

    def fail(_self):
        raise AssertionError("slim_entry 不应调用 to_dict")

    monkeypatch.setattr(schema.IndexEntry, "to_dict", fail)
    slim = slim_entry(entry)
    assert slim["files"] == [{"role": "texture", "path": "assets/x/ab/x.png"}]


def test_slim_entry_rejects_unsafe_file_paths():
    """反斜杠、冒号、``..``、空段都不能进分片:前端会拿它拼 URL。"""
    for bad in ("../x.png", "a\\b.png", "C:/x.png", "/abs.png", "a//b.png", "a/./b.png", ""):
        with pytest.raises(ViewIndexError):
            slim_entry(_entry("k", files=[{"path": bad, "role": "texture"}]))


def test_slim_entry_rejects_entry_without_key():
    """没有 key 的条目无法被观看层寻址,直接拒绝而不是塞个空串。"""
    with pytest.raises(ViewIndexError, match="缺 key"):
        slim_entry({"kind": "chara", "files": []})


def test_slim_entry_rejects_unknown_object():
    """既不是映射也没有 to_dict 的入参是调用方 bug,明确报错。"""
    with pytest.raises(ViewIndexError, match="to_dict"):
        slim_entry(object())


# --- 分片组装 ---------------------------------------------------------------


def test_build_shards_groups_by_kind():
    """一类一个分片,条目在同一分片内保持索引原顺序。"""
    docs = build_shards(
        [
            _entry("a", kind="chara"),
            _entry("b", kind="voice"),
            _entry("c", kind="chara"),
        ],
        game="tskx",
        generation="g0051",
        split_voice=True,
    )

    assert sorted(docs) == ["chara.json", MANIFEST_NAME, "voice-b.json"]
    assert [row["key"] for row in docs["chara.json"]["entries"]] == ["a", "c"]
    assert [row["key"] for row in docs["voice-b.json"]["entries"]] == ["b"]
    assert docs["voice-b.json"]["selector"] == "b"
    assert docs["chara.json"]["kind"] == "chara"
    assert docs["chara.json"]["game"] == "tskx"
    assert docs["chara.json"]["generation"] == "g0051"


def test_build_shards_splits_voice_by_filename_prefix():
    """语音按文件名前缀拆片:同前缀归一片,不同前缀各一片。"""
    docs = build_shards(
        [
            _entry("Assets/Sound/Voice/MainScenario/MainScenario0001/a014_002_0001.ogg", kind="voice"),
            _entry("Assets/Sound/Voice/MainScenario/MainScenario0001/a014_002_0002.ogg", kind="voice"),
            _entry("Assets/Sound/BgVoice/a052_003_0001.ogg", kind="voice"),
        ],
        game="tskx",
        generation="g0051",
        split_voice=True,
    )

    assert [row["key"].rsplit("/", 1)[-1] for row in docs["voice-a014.json"]["entries"]] == [
        "a014_002_0001.ogg",
        "a014_002_0002.ogg",
    ]
    assert [row["key"].rsplit("/", 1)[-1] for row in docs["voice-a052.json"]["entries"]] == [
        "a052_003_0001.ogg",
    ]
    assert docs[MANIFEST_NAME]["counts"]["kinds"] == {"voice": 3}


def test_build_shards_splits_book_voices_by_unit():
    """``vo_<单位>_<编号>`` 取前两段,避免整个图鉴语音压进一片。"""
    docs = build_shards(
        [
            _entry("Assets/Sound/Voice/1002002/vo_c1002002_0001.ogg", kind="voice"),
            _entry("Assets/Sound/Voice/1002003/vo_c1002003_0001.ogg", kind="voice"),
        ],
        game="tskx",
        generation="g0051",
        split_voice=True,
    )
    assert "voice-vo-c1002002.json" in docs
    assert "voice-vo-c1002003.json" in docs


def test_build_shards_auto_keeps_small_voice_whole():
    """条目少、前缀又散时不拆:拆开只会增加请求数,不会减少首屏。"""
    docs = build_shards(
        [_entry("a1", kind="voice"), _entry("b1", kind="voice")],
        game="tskx",
        generation="g0051",
    )
    assert "voice.json" in docs
    assert not any(name.startswith("voice-") for name in docs)


def test_build_shards_auto_splits_when_prefixes_group_tracks():
    """足够多的音轨且前缀确实归并了多条时才自动拆。"""
    rows = [
        _entry(f"a_{n:03d}", kind="voice") for n in range(60)
    ] + [
        _entry(f"b_{n:03d}", kind="voice") for n in range(60)
    ]
    docs = build_shards(rows, game="tskx", generation="g0051")
    assert "voice-a.json" in docs and "voice-b.json" in docs
    assert "voice.json" not in docs


def test_build_shards_auto_keeps_one_prefix_per_track_whole():
    """一条一个前缀的库(如按数字编号的语音)不拆成上千片。"""
    rows = [_entry(f"{n:08d}", kind="voice") for n in range(100)]
    docs = build_shards(rows, game="tskx", generation="g0051")
    assert "voice.json" in docs
    assert sum(name.startswith("voice-") for name in docs) == 0


def test_build_shards_puts_unsafe_voice_prefix_in_misc():
    """前缀含非字母数字时归入 misc,不让它决定文件名。"""
    docs = build_shards(
        [_entry("Assets/Sound/Voice/a@014_1.ogg", kind="voice")],
        game="tskx",
        generation="g0051",
        split_voice=True,
    )
    assert docs["voice-misc.json"]["entries"][0]["key"].endswith("a@014_1.ogg")
    assert docs["voice-misc.json"]["selector"] == "misc"


def test_build_shards_manifest_counts_and_order():
    """分片清单按类别名排序列出分片,并给出总数与分类计数。"""
    docs = build_shards(
        [_entry("v", kind="voice"), _entry("c1", kind="chara"), _entry("c2", kind="chara")],
        game="tskx",
        generation="g0051",
        asset_version="v9",
        split_voice=True,
    )
    manifest = docs[MANIFEST_NAME]

    assert manifest["schema"] == SCHEMA
    assert manifest["source_asset_version"] == "v9"
    assert manifest["counts"] == {"entries": 3, "kinds": {"chara": 2, "voice": 1}}
    assert manifest["shards"] == [
        {"kind": "chara", "file": "chara.json", "entries": 2},
        {"kind": "voice", "file": "voice-v.json", "entries": 1, "selector": "v"},
    ]


def test_build_shards_skips_empty_kinds():
    """没有条目的类别不产出空分片,避免一堆 0 条目的文件。"""
    docs = build_shards([_entry("a", kind="chara")], game="tskx", generation="g0001")
    assert "voice.json" not in docs
    assert docs[MANIFEST_NAME]["counts"]["kinds"] == {"chara": 1}


def test_build_shards_maps_unknown_kinds_to_other():
    """未知类别归入 other 分片,不丢条目也不让文件名跑出预期集合。"""
    docs = build_shards(
        [_entry("x", kind="not-a-kind"), _entry("y", kind="other")],
        game="tskx",
        generation="g0001",
    )
    assert [row["key"] for row in docs["other.json"]["entries"]] == ["x", "y"]
    assert docs[MANIFEST_NAME]["counts"]["kinds"] == {"other": 2}


def test_build_shards_without_entries_has_empty_manifest():
    """空代际也能生成清单(只有计数为 0),观看层据此判断"这一代没东西"。"""
    docs = build_shards([], game="tskx", generation="g0001")
    assert list(docs) == [MANIFEST_NAME]
    assert docs[MANIFEST_NAME]["counts"] == {"entries": 0, "kinds": {}}


def test_build_shards_omits_asset_version_when_empty():
    """没有源版本时不写空字段,免得观看层把空串当成已知版本。"""
    docs = build_shards([], game="tskx", generation="g0001")
    assert "source_asset_version" not in docs[MANIFEST_NAME]


# --- 落盘形态 ---------------------------------------------------------------


def test_encode_shards_puts_manifest_first_and_uses_view_prefix():
    """分片清单排第一(观看层先读它),路径都在 ``view/`` 下。"""
    docs = build_shards([_entry("a", kind="chara")], game="tskx", generation="g0001")
    encoded = encode_shards(docs)

    assert [path for path, _ in encoded] == [f"{VIEW_DIR}/{MANIFEST_NAME}", f"{VIEW_DIR}/chara.json"]
    assert json.loads(encoded[0][1].decode("utf-8"))["generation"] == "g0001"


def test_encode_shards_is_compact_and_keeps_chinese():
    """紧凑序列化(无空格缩进)且不转义中文:分片是给浏览器解析的,越小越好。"""
    docs = build_shards([_entry("剧情/第一话")], game="tskx", generation="g0001")
    payload = dict(encode_shards(docs))[f"{VIEW_DIR}/chara.json"]

    assert b' ' not in payload.split(b'"key"')[1][:3]
    assert "剧情/第一话".encode() in payload


# --- 读取与校验 -------------------------------------------------------------


def _write_manifest(tmp_path, doc) -> "object":
    """把一份分片清单写到 ``tmp_path/view/index.json``。

    Args:
        tmp_path: 临时目录(当作代际根或 ``view/`` 的父目录)。
        doc: 清单内容(可以是字符串,用于造坏 JSON)。

    Returns:
        Path: 写入的文件路径。
    """
    path = tmp_path / VIEW_DIR / MANIFEST_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


def test_read_manifest_returns_none_when_missing(tmp_path):
    """没有分片是正常情况(旧代际),返回 None 而不是抛错。"""
    assert read_shard_manifest(tmp_path / VIEW_DIR) is None


@pytest.mark.parametrize(
    "doc",
    ["{", "[]", {"schema": 2, "shards": []}, {"schema": SCHEMA, "shards": "x"}],
)
def test_read_manifest_rejects_broken_documents(tmp_path, doc):
    """坏 JSON、非对象、版本不符、shards 不是数组 —— 一律当作"没有分片"。"""
    _write_manifest(tmp_path, doc)
    assert read_shard_manifest(tmp_path / VIEW_DIR) is None


def test_read_manifest_accepts_valid_document(tmp_path):
    """合法清单原样返回,由调用方再校验身份字段。"""
    _write_manifest(tmp_path, {"schema": SCHEMA, "game": "tskx", "shards": []})
    doc = read_shard_manifest(tmp_path / VIEW_DIR)
    assert doc is not None and doc["game"] == "tskx"


def test_shard_files_filters_unsafe_declarations():
    """清单来自磁盘:文件名必须恰好是 ``<kind>.json``,``..`` 之类一律丢掉。"""
    manifest = {
        "shards": [
            {"kind": "chara", "file": "chara.json", "entries": 2},
            {"kind": "voice", "file": "../voice.json", "entries": 1},
            {"kind": "voice", "file": "voice-a014.json", "entries": 3, "selector": "a014"},
            {"kind": "voice", "file": "voice-a015.json", "entries": 4, "selector": "a016"},
            {"kind": "voice", "file": "voice.json", "entries": 5},
            {"kind": "bg", "file": "bg.txt", "entries": 1},
            {"kind": "not-a-kind", "file": "not-a-kind.json", "entries": 1},
            {"kind": "other", "file": "other.json"},
            "chara.json",
        ]
    }
    assert shard_files(manifest) == [
        {"kind": "chara", "file": "chara.json", "entries": 2},
        {"kind": "voice", "file": "voice-a014.json", "entries": 3, "selector": "a014"},
        {"kind": "voice", "file": "voice.json", "entries": 5},
        {"kind": "other", "file": "other.json", "entries": 0},
    ]


def test_total_entries_prefers_manifest_count():
    """清单里的总数可信时直接用,不必再加一遍分片。"""
    assert total_entries({"counts": {"entries": 9}}, [{"entries": 1}]) == 9


def test_total_entries_falls_back_to_sum():
    """清单计数缺失/不可信时按分片求和,不把总数报成 0。"""
    assert total_entries({}, [{"entries": 2}, {"entries": 3}]) == 5
    assert total_entries({"counts": {"entries": "9"}}, [{"entries": 2}]) == 2
