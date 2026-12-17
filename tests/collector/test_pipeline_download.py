"""下载并发与去重测试:同名包只取一次,并发不改变采集结果。"""

import json
import threading
import time

import pytest

from collector.pipeline import ProgressEvent, Scope, collect
from collector.unity import ExportResult


class _Module:
    """带缓存的确定性模块:记录真正下载了哪些包。"""

    GAME_ID = "tskx"
    stream_bundles = True

    def __init__(self, *, fail_name=None):
        self.fail_name = fail_name
        self.fetched: list[str] = []
        self.inflight = 0
        self.max_inflight = 0
        self._cache: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def fetch_bundle(self, ref, *, cache_dir, source, opener):
        """首下记到 ``fetched`` 并占一个在途位;之后命中进程内缓存直接返回。"""
        name = str(ref["name"] if isinstance(ref, dict) else ref.name)
        with self._lock:
            if name in self._cache:
                return self._cache[name]
            failing = name == self.fail_name
            if not failing:
                self.inflight += 1
                self.max_inflight = max(self.max_inflight, self.inflight)
        if failing:
            raise RuntimeError(f"fetch failed: {name}")
        try:
            # 50ms 给线程启动留出余量:10ms 在负载高的机器上可能短于
            # 下一个工作线程的启动耗时,导致 max_inflight 假性为 1。
            time.sleep(0.05)
        finally:
            with self._lock:
                self.inflight -= 1
        raw = ("bundle-" + name).encode("utf-8")
        with self._lock:
            self._cache[name] = raw
            self.fetched.append(name)
        return raw

    def export_bundle(self, raw, entries):
        """为每个计划项返回一份确定性素材。"""
        return ExportResult(
            files=[(entry["key"], entry["role"], "asset.bin", b"asset") for entry in entries]
        )

    def known_sections(self):
        """测试清单只使用一段。"""
        return ["assets"]

    def classify(self, key):
        """测试素材统一按背景处理。"""
        return {"kind": "bg"}

    def build_derived(self, index, generation_root):
        """返回一份可跟踪的派生文件。"""
        return {"catalog.json": b"derived"}


def _index(path, entries):
    """写一份下载清单;``entries`` 为 (key, bundle 名) 列表。"""
    doc = {
        "schema": 1,
        "game": "tskx",
        "source_asset_version": "v1",
        "catalog_hash": "h",
        "entries": [
            {
                "key": key,
                "kind": "bg",
                "section": "assets",
                "group": "all",
                "role": "texture",
                "tags": [],
                "bundle_refs": [{"name": bundle}],
                "depends_on": [],
            }
            for key, bundle in entries
        ],
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _collect(root, index_path, module, *, workers):
    """跑一次不联网的采集。"""
    return collect(
        root,
        "tskx",
        Scope(),
        "https://example.invalid/",
        root / "cache",
        index_path,
        module=module,
        prune_keep=0,
        download_workers=workers,
    )


#: 7 条素材、5 个唯一包:两条共用 ``b-shared``,另有两条共用 ``b-second``。
_ENTRIES = [
    ("Assets/a.asset", "b-one"),
    ("Assets/b.asset", "b-shared"),
    ("Assets/c.asset", "b-shared"),
    ("Assets/d.asset", "b-three"),
    ("Assets/e.asset", "b-second"),
    ("Assets/f.asset", "b-second"),
    ("Assets/g.asset", "b-last"),
]


def test_parallel_download_fetches_each_bundle_once(tmp_path):
    """4 并发下载:7 条素材只对应 5 次下载,没有重复取包。"""
    library = tmp_path / "library"
    library.mkdir()
    module = _Module()
    index_path = _index(tmp_path / "download.json", _ENTRIES)

    result = _collect(library, index_path, module, workers=4)

    # 每个唯一包只真正下载一次；边下边导出直接消费下载字节,不再从缓存重读。
    assert sorted(module.fetched) == [
        "b-last", "b-one", "b-second", "b-shared", "b-three",
    ]
    assert len(result.entries) == len(_ENTRIES)
    assert all(entry.complete for entry in result.entries)


def test_parallel_download_actually_overlaps(tmp_path):
    """4 并发时确实有多个取包同时在途;串行时始终只有一个。"""
    parallel_module = _Module()
    parallel_lib = tmp_path / "parallel"
    parallel_lib.mkdir()
    _collect(parallel_lib, _index(tmp_path / "p.json", _ENTRIES), parallel_module, workers=4)
    assert parallel_module.max_inflight >= 2

    serial_module = _Module()
    serial_lib = tmp_path / "serial"
    serial_lib.mkdir()
    _collect(serial_lib, _index(tmp_path / "s.json", _ENTRIES), serial_module, workers=1)
    assert serial_module.max_inflight == 1


def test_parallel_and_serial_produce_the_same_index(tmp_path):
    """同一份清单,4 并发与串行的条目与文件清单一致。"""
    serial_lib = tmp_path / "serial"
    serial_lib.mkdir()
    parallel_lib = tmp_path / "parallel"
    parallel_lib.mkdir()
    serial = _collect(
        serial_lib, _index(tmp_path / "serial.json", _ENTRIES), _Module(), workers=1
    )
    parallel = _collect(
        parallel_lib, _index(tmp_path / "parallel.json", _ENTRIES), _Module(), workers=4
    )

    def shape(index):
        return [
            (entry.key, entry.complete, [(f.role, f.bytes) for f in entry.files])
            for entry in index.entries
        ]

    assert shape(serial) == shape(parallel)
    assert serial.generation == parallel.generation == "g0001"


def test_parallel_download_reports_every_unique_bundle(tmp_path):
    """进度事件按唯一包数上报,不是按引用数。"""
    library = tmp_path / "library"
    library.mkdir()
    events: list[ProgressEvent] = []
    module = _Module()
    index_path = _index(tmp_path / "download.json", _ENTRIES)

    collect(
        library,
        "tskx",
        Scope(),
        "https://example.invalid/",
        library / "cache",
        index_path,
        module=module,
        prune_keep=0,
        download_workers=4,
        on_progress=events.append,
    )

    download = [event for event in events if event.phase == "download"]
    assert download[0].total == 5
    assert download[-1].done == 5


def test_streaming_export_starts_before_all_bundles_finish(tmp_path):
    """流式模块边下边导出:导出结果在各包下载过程中生成,最后一个包下完即可发布。"""
    library = tmp_path / "library"
    library.mkdir()
    events: list[ProgressEvent] = []
    module = _Module()
    consumed: list[str] = []
    original = module.export_bundle

    def export_bundle(raw, entries):
        """记录实际导出的包名；包名编码在字节里。"""
        consumed.append(raw.decode("utf-8"))
        return original(raw, entries)

    module.export_bundle = export_bundle
    index_path = _index(tmp_path / "download.json", _ENTRIES)

    collect(
        library,
        "tskx",
        Scope(),
        "https://example.invalid/",
        library / "cache",
        index_path,
        module=module,
        prune_keep=0,
        download_workers=2,
        on_progress=events.append,
    )

    assert sorted(consumed) == [
        "bundle-b-last", "bundle-b-one", "bundle-b-second",
        "bundle-b-shared", "bundle-b-three",
    ]
    downloads = [event for event in events if event.phase == "download"]
    exports = [event for event in events if event.phase == "export"]
    assert downloads[-1].done == 5
    assert len(exports) == 1, '导出不再逐包刷进度,下载结束后汇总一次'
    assert exports[0].done == len(_ENTRIES)
    # 导出事件必须排在最后一次下载之后,进度条不会提前跳到 65%。
    assert events.index(exports[0]) > events.index(downloads[-1])


def test_fetch_failure_aborts_without_publishing(tmp_path):
    """任一下载失败:整轮失败,不留下已激活代际。"""
    library = tmp_path / "library"
    library.mkdir()
    index_path = _index(tmp_path / "download.json", _ENTRIES)

    with pytest.raises(RuntimeError, match="fetch failed"):
        _collect(library, index_path, _Module(fail_name="b-three"), workers=4)

    assert not (library / "tskx" / "index" / "g0001.json").exists()


def test_partial_download_keeps_old_entry_and_publishes_the_rest(tmp_path):
    """更新任务里单个包失败只丢该条目,其余已下内容照常发布。"""
    library = tmp_path / "library"
    library.mkdir()
    first = _collect(
        library, _index(tmp_path / "download.json", _ENTRIES), _Module(), workers=1
    )
    assert first.generation == "g0001"

    changed = [*_ENTRIES, ("Assets/new.asset", "b-broken")]
    result = collect(
        library,
        "tskx",
        Scope(),
        "https://example.invalid/",
        library / "cache",
        _index(tmp_path / "download-2.json", changed),
        module=_Module(fail_name="b-broken"),
        prune_keep=0,
        download_workers=1,
        partial_downloads=True,
    )

    assert result.generation == "g0002"
    keys = {entry.key for entry in result.entries}
    assert "Assets/new.asset" not in keys
    assert {key for key, _bundle in _ENTRIES} <= keys


def test_invalid_worker_count_falls_back_to_serial(tmp_path):
    """``download_workers<=0`` 视作串行,不抛错也不开线程池。"""
    library = tmp_path / "library"
    library.mkdir()
    module = _Module()

    result = _collect(
        library, _index(tmp_path / "download.json", _ENTRIES), module, workers=0
    )

    assert len(module.fetched) == 5
    assert result.generation == "g0001"


def test_download_progress_reports_real_bytes_and_total(tmp_path):
    """下载阶段按实际字节累加;清单尺寸齐全时给总量,缺一项就只报已完成。"""
    from collector.pipeline import _download_bundles
    from core.library.schema import SourceRef

    module = _Module()
    events = []
    bundles = {
        "a-one": {"name": "a-one", "bytes": len(b"bundle-a-one")},
        "b-two": {"name": "b-two", "bytes": len(b"bundle-b-two")},
    }
    _download_bundles(
        bundles, module, "https://example.invalid/", tmp_path / "cache", None,
        SourceRef("v1", "h"), stream_bundles=True, download_workers=1,
        on_progress=events.append,
    )

    downloads = [event for event in events if event.phase == "download"]
    assert [event.bytes_done for event in downloads] == [
        len(b"bundle-a-one"),
        len(b"bundle-a-one") + len(b"bundle-b-two"),
    ]
    assert all(event.bytes_total == sum(len(b"bundle-" + name.encode()) for name in bundles)
               for event in downloads)
    assert downloads[-1].percent == 65.0

    unknown = []
    _download_bundles(
        {"a-one": {"name": "a-one", "bytes": 0}}, module, "https://example.invalid/",
        tmp_path / "cache", None, SourceRef("v1", "h"), stream_bundles=True,
        download_workers=1, on_progress=unknown.append,
    )
    event = [item for item in unknown if item.phase == "download"][-1]
    assert event.bytes_done == len(b"bundle-a-one")
    assert event.bytes_total is None


def test_cancel_does_not_wait_for_stuck_fetch(tmp_path):
    """在途取包卡住时取消要立即抛 Cancelled，不等请求超时，也不阻塞后续任务。"""
    from collector.pipeline import Cancelled
    from core.library.locks import game_collection_lock

    started = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()

    class _StuckModule(_Module):
        def fetch_bundle(self, ref, *, cache_dir, source, opener):
            name = str(ref["name"] if isinstance(ref, dict) else ref.name)
            started.set()
            release.wait(30)
            return ("bundle-" + name).encode("utf-8")

    library = tmp_path / "library"
    library.mkdir()
    index_path = _index(tmp_path / "download.json", _ENTRIES[:2])
    outcome: dict = {}

    def run():
        try:
            collect(
                library, "tskx", Scope(), "https://example.invalid/",
                library / "cache", index_path, module=_StuckModule(), prune_keep=0,
                download_workers=2, should_cancel=cancelled.is_set,
            )
        except BaseException as exc:
            outcome["error"] = exc
        else:
            outcome["error"] = None

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    assert started.wait(5)
    cancelled.set()
    try:
        worker.join(timeout=2)
        assert not worker.is_alive(), "取消仍被卡住的下载线程拖住"
        assert isinstance(outcome["error"], Cancelled)
        # 取消后采集锁已释放，下一个任务或 Repair 不必等原来的请求超时。
        with game_collection_lock(library, "tskx"):
            pass
    finally:
        release.set()


@pytest.mark.parametrize(
    ("stream_bundles", "workers"),
    [(False, 4), (True, 1), (False, 1)],
)
def test_cancel_does_not_wait_for_stuck_fetch_in_every_mode(
    tmp_path, stream_bundles, workers
):
    """非流式并发与串行取包同样用守护池,取消不等卡住的请求。"""
    from collector.pipeline import Cancelled, _download_bundles
    from core.library.schema import SourceRef

    started = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()

    class _StuckModule(_Module):
        def fetch_bundle(self, ref, *, cache_dir, source, opener):
            name = str(ref["name"] if isinstance(ref, dict) else ref.name)
            started.set()
            release.wait(30)
            return ("bundle-" + name).encode("utf-8")

    driver_error: dict = {}

    def call():
        try:
            _download_bundles(
                {"stuck": {"name": "stuck"}, "other": {"name": "other"}},
                _StuckModule(), "https://example.invalid/", tmp_path / "cache", None,
                SourceRef("v1", "h"), stream_bundles=stream_bundles,
                download_workers=workers, should_cancel=cancelled.is_set,
                on_bundle=(lambda name, raw: None) if stream_bundles else None,
            )
        except BaseException as exc:
            driver_error["error"] = exc
        else:
            driver_error["error"] = None

    driver = threading.Thread(target=call, daemon=True)
    driver.start()
    assert started.wait(5)
    cancelled.set()
    try:
        driver.join(timeout=2)
        assert not driver.is_alive()
        assert isinstance(driver_error["error"], Cancelled)
    finally:
        release.set()


def test_update_artifacts_and_summary_are_published_with_the_generation(tmp_path):
    """模块更新产物进入新索引，终态最后一条进度保留本次更新摘要。"""
    class _UpdateModule(_Module):
        generation_artifact_replace_tags = ("story-program", "story-catalog")

        def build_generation_artifacts(self, index, generation_root, *, previous_index=None):
            return {
                "story/catalog.json": {
                    "data": b'{"schema":1,"entries":[]}',
                    "kind": "other",
                    "group": "story",
                    "tags": ["story-catalog"],
                    "source_bundles": [],
                    "depends_on": [],
                    "complete": True,
                    "ext": {},
                },
            }

        def completion_message(self):
            return "本次更新：没有新增或变化的角色、剧情章节。"

    library = tmp_path / "library"
    library.mkdir()
    module = _UpdateModule()
    events = []
    index_path = _index(tmp_path / "download.json", _ENTRIES[:1])

    result = collect(
        library,
        "tskx",
        Scope(),
        "https://example.invalid/",
        library / "cache",
        index_path,
        module=module,
        prune_keep=0,
        on_progress=events.append,
    )

    catalog_entry = next(entry for entry in result.entries if entry.key == "story/catalog.json")
    assert "story-catalog" in catalog_entry.tags
    assert (library / "tskx" / "story" / "catalog.json").is_file()
    assert events[-1].message == "本次更新：没有新增或变化的角色、剧情章节。"
