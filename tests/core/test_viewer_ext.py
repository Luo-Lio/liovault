"""观看扩展写入矩阵：索引引用、精确记账、路径边界和发布后篡改。"""

import hashlib

import pytest

from core.library import manifest, paths
from core.library.schema import IndexEntry
from core.library.verify import verify_generation
from core.library.writer import GenerationWriter


def test_add_viewer_ext_is_indexed_and_verified(tmp_library, source_ref):
    """给定空库和来源，核对扩展索引字段及校验；无返回，失败抛断言；O(文件大小)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    f = w.add_viewer_ext("tskx-ui.json", b'{"schema":1}')
    assert f.path == "viewer-ext/tskx-ui.json"
    entry = w.viewer_ext_entry()
    assert entry.to_dict() == {
        "key": "viewer-ext/tskx-ui.json", "kind": "other", "group": "viewer-ext",
        "tags": ["viewer-ext"], "files": [{
            "path": "viewer-ext/tskx-ui.json", "role": "text", "bytes": 12,
            "sha256": hashlib.sha256(b'{"schema":1}').hexdigest(),
        }], "source_bundles": [], "depends_on": [], "complete": True, "ext": {},
        "closure_issues": [],
    }
    w.write_index(source_ref, [entry])
    assert w.verify_staging().ok


def test_unreferenced_viewer_ext_fails_staging(tmp_library, source_ref):
    """空库内已记账但未索引的扩展必须失败；无返回，失败抛断言；O(文件大小)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    w.add_viewer_ext("tskx-ui.json", b"{}")
    w.write_index(source_ref, [])
    report = w.verify_staging()
    assert not report.ok and any("viewer-ext" in f for f in report.failures)


def test_extra_unaccounted_file_fails_staging(tmp_library, source_ref):
    """空库中旁路写入的扩展须报路径；无返回，失败抛断言；O(文件数)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    w.write_index(source_ref, [])
    w.stage_derived("viewer-ext/stray.json", b"{}")
    report = w.verify_staging()
    assert not report.ok
    assert any("viewer-ext/stray.json" in failure for failure in report.failures)


def test_verify_generation_covers_viewer_ext(tmp_library_published):
    """给定已提交活树，篡改扩展须使当前索引快速校验失败。"""
    active = manifest.read_manifest(tmp_library_published).games[0]
    assert active.generation == "g0001"
    assert verify_generation(tmp_library_published, "tskx", "g0001").ok
    (tmp_library_published / "tskx" / "viewer-ext" / "tskx-ui.json").write_bytes(b"tampered")
    assert not verify_generation(tmp_library_published, "tskx", "g0001").ok


def test_viewer_ext_relpath_rejects_traversal_and_reserved_names():
    """无参数，枚举非法扩展名；无返回，漏拒绝时抛断言；O(输入总长度)。"""
    for bad in ("../x.json", "a/b.json", "CON.json", "x.json ", "", None, [], {},
                "a\\b.json", "x.json.", "x:stream", "x\x00.json"):
        with pytest.raises(paths.UnsafePath):
            paths.viewer_ext_relpath(bad)


def test_add_raw_rejects_traversal(tmp_library):
    """给定空库，非法相对路径一律 UnsafePath；无返回，漏拒绝抛断言；O(输入总长度)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    for bad in ("../x.json", "/abs.json", "C:/x.json", "assets/../x.json", "", None,
                [], {}, "CON.json", "a/x.json ", "a/x:stream", "a//x.json"):
        with pytest.raises(paths.UnsafePath):
            w.add_raw(bad, b"{}", "text")


def test_add_raw_allows_nested_relative_paths(tmp_library):
    """给定空库，允许一层及多层目录；无返回，失败抛断言；O(路径与数据大小)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    assert w.add_raw("viewer-ext/tskx-ui.json", b"{}", "text").path == "viewer-ext/tskx-ui.json"
    assert w.add_raw("stories/a/b.json", b"{}", "text").path == "stories/a/b.json"


def test_index_json_is_exempt_from_the_exact_set_rule(tmp_library, source_ref):
    """给定空索引，结构文件不算旁路文件；无返回，失败抛断言；O(索引大小)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    w.write_index(source_ref, [])
    assert w.verify_staging().ok


@pytest.mark.parametrize("relpath", ["stray.bin", "assets/other/a/stray.bin", "stories/a/b/stray.bin"])
def test_orphan_active_tree_files_do_not_fail_fast_verification(tmp_library, source_ref, relpath):
    """活树中未被本索引引用的遗留文件不影响按索引的快速校验。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    w.write_index(source_ref, [])
    target = w.staging_dir / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"stray")
    report = w.verify_staging()
    assert report.ok


def test_all_write_paths_are_accounted_including_asset_reuse(tmp_library, source_ref):
    """给定库和来源，覆盖普通写入、去重、空字节、反斜杠与深目录；O(数据总量)。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    first = w.add_file("bg", "texture", "a.png", b"png")
    reused = w.add_file("bg", "texture", "a.png", b"png")
    assert reused.path == first.path
    raw = [w.add_raw(path, b"", "custom-role") for path in (
        "root.bin", "stories\\a.json", "stories/a/b.json", "stories/a/b/c.json",
    )]
    assert [file.path for file in raw] == [
        "root.bin", "stories/a.json", "stories/a/b.json", "stories/a/b/c.json",
    ]
    assert all(file.role == "custom-role" and file.bytes == 0 for file in raw)
    w.write_index(source_ref, [IndexEntry("k", "other", "g", [], [first, *raw], [], [], True, {})])
    assert w._written == {first.path, *(file.path for file in raw)}
    assert w.verify_staging().ok


def test_missing_unreferenced_file_does_not_fail_fast_verification(tmp_library, source_ref):
    """已不被候选索引引用的资产缺失，不影响该索引的快速校验。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    file = w.add_raw("stories/a.json", b"{}", "text")
    w.write_index(source_ref, [])
    (w.staging_dir / file.path).unlink()
    report = w.verify_staging()
    assert report.ok


def test_rewriting_viewer_ext_requires_a_new_index_transaction(tmp_library, source_ref):
    """已写索引后改写扩展会使校验失败，新版本需另建索引事务。"""
    w = GenerationWriter(tmp_library, "tskx", "g0001")
    w.add_viewer_ext("tskx-ui.json", b"{}")
    w.write_index(source_ref, [w.viewer_ext_entry()])
    assert w.verify_staging().ok
    file = w.add_viewer_ext("tskx-ui.json", b'{"schema":1}')
    assert (w.derived_staging / file.path).read_bytes() == b'{"schema":1}'
    with pytest.raises(RuntimeError):
        w.publish()
    w.abort()

    next_writer = GenerationWriter(tmp_library, "tskx", "g0002")
    next_writer.add_viewer_ext("tskx-ui.json", b'{"schema":1}')
    next_writer.write_index(source_ref, [next_writer.viewer_ext_entry()])
    assert next_writer.verify_staging().ok
    next_writer.publish()
    assert (tmp_library / "tskx" / file.path).read_bytes() == b'{"schema":1}'


def test_viewer_ext_entry_requires_a_written_extension(tmp_library):
    """给定空库，未写入扩展不得凭空合成索引；无返回，漏拒绝抛断言；O(1)。"""
    with pytest.raises(RuntimeError):
        GenerationWriter(tmp_library, "tskx", "g0001").viewer_ext_entry()
