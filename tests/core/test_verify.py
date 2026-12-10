# tests/core/test_verify.py
import json

import pytest

from core.library import manifest, schema
from core.library.verify import VerifyReport, verify_generation
from core.library.writer import GenerationWriter


def _published(tmp_path, complete=True, depends=()):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    w.write_index(schema.SourceRef("v1", "h"),
                  [schema.IndexEntry("k", "bg", "g", [], [f], [], list(depends), complete, {})])
    assert w.verify_staging().ok
    w.publish()
    return f

def test_verify_passes(tmp_path):
    _published(tmp_path)
    r = verify_generation(tmp_path, "tskx", "g0001")
    assert r.ok and r.checked == 1 and r.failures == []

def test_verify_detects_tampering_and_missing(tmp_path):
    f = _published(tmp_path)
    p = tmp_path / "tskx" / f.path
    p.write_bytes(b"tampered")
    assert not verify_generation(tmp_path, "tskx", "g0001").ok
    p.unlink()
    assert "缺文件" in " ".join(verify_generation(tmp_path, "tskx", "g0001").failures)

def test_verify_staging_detects_tampered_index(tmp_path):
    """写入后索引被改写时，发布前校验必须失败。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {}, [])],
    )
    index_path = tmp_path / "tskx" / "index" / "g0001.json"
    index_path.write_text(
        index_path.read_text(encoding="utf-8").replace('"v1"', '"v2"'),
        encoding="utf-8",
    )

    report = w.verify_staging()

    assert not report.ok
    assert "不一致" in " ".join(report.failures)


def test_verify_staging_detects_missing_and_wrong_size(tmp_path):
    """发布前校验用整树扫描结果核对条目文件，缺文件与字节数不符都要报出来。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})],
    )
    target = tmp_path / "tskx" / f.path
    target.write_bytes(b"longer than data")
    report = w.verify_staging()
    assert not report.ok
    assert any("字节数不符" in failure for failure in report.failures)

    target.unlink()
    report = w.verify_staging()
    assert not report.ok
    assert any("缺文件" in failure for failure in report.failures)


def test_verify_staging_rejects_symlinked_asset(tmp_path):
    """整树扫描仍拒绝符号链接，不能靠换掉条目文件绕过路径检查。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {})],
    )
    target = tmp_path / "tskx" / f.path
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"data")
    target.unlink()
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")

    report = w.verify_staging()

    assert not report.ok
    assert any("符号链接" in failure for failure in report.failures)


def test_verify_generation_rejects_symlinked_asset(tmp_path):
    """快速校验不跟随符号链接，链接到外部文件不能通过。"""
    f = _published(tmp_path)
    target = tmp_path / "tskx" / f.path
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"data")
    target.unlink()
    try:
        target.symlink_to(outside)
    except OSError:
        pytest.skip("当前环境不允许创建符号链接")

    report = verify_generation(tmp_path, "tskx", "g0001")

    assert not report.ok
    assert any("符号链接" in failure for failure in report.failures)


def test_verify_generation_uses_supplied_file_sizes(tmp_path):
    """快速校验命中扫描表时不再 stat，表里的字节数不符仍要失败。"""
    f = _published(tmp_path)

    assert verify_generation(tmp_path, "tskx", "g0001", file_sizes={}).ok
    report = verify_generation(
        tmp_path, "tskx", "g0001", file_sizes={f.path: f.bytes + 1}
    )

    assert not report.ok
    assert any("字节数不符" in failure for failure in report.failures)


def test_verify_generation_ignores_index_for_other_generation(tmp_path):
    """传入的索引与目标代际不符时丢弃它，仍按磁盘上的索引校验。"""
    _published(tmp_path)
    other = GenerationWriter(tmp_path, "tskx", "g0002")
    f = other.add_file("bg", "texture", "y.png", b"other")
    index = other.write_index(
        schema.SourceRef("v2", "h2"),
        [schema.IndexEntry("k2", "bg", "g", [], [f], [], [], True, {})],
    )
    assert other.verify_staging().ok
    other.publish()

    report = verify_generation(tmp_path, "tskx", "g0001", index=index)

    assert report.ok


def test_commit_reuses_verified_index_without_reparsing(tmp_path, monkeypatch):
    """writer 提交时复用已校验的索引，不再重解析大文件。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    index = w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {}, [])],
    )
    w.add_view_shards(index)
    assert w.verify_staging().ok

    def _boom(*_args, **_kwargs):
        raise AssertionError("提交时不应重新解析索引")

    monkeypatch.setattr(manifest.GenerationIndex, "from_dict", classmethod(_boom))
    monkeypatch.setattr(manifest, "_check_disk_index", _boom)

    w.commit(index)

    assert (tmp_path / "manifest.json").is_file()


def test_commit_accepts_preverified_report_without_rescanning(tmp_path, monkeypatch):
    """采集主流程传入刚完成的校验报告时，提交不再重扫整树文件。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    index = w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {}, [])],
    )
    report = w.verify_staging()
    assert report.ok

    def _boom(*_args, **_kwargs):
        raise AssertionError("提交时不应重新扫描暂存文件")

    monkeypatch.setattr(w, "verify_staging", _boom)

    w.commit(index, report=report)

    assert (tmp_path / "manifest.json").is_file()


def test_commit_rejects_failed_preverified_report(tmp_path):
    """调用方传入失败报告时，提交必须拒绝，不能当成已通过。"""
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    index = w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry("k", "bg", "g", [], [f], [], [], True, {}, [])],
    )
    assert w.verify_staging().ok

    with pytest.raises(RuntimeError):
        w.commit(index, report=VerifyReport(False, 0, ["索引被改写"], []))


def test_complete_entry_without_files_fails(tmp_path):
    _published(tmp_path)
    p = tmp_path / "tskx" / "index" / "g0001.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["entries"].append({"key": "k2", "kind": "bg", "group": "g", "tags": [], "files": [],
                           "source_bundles": [], "depends_on": [], "complete": True, "ext": {}})
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert "无文件" in " ".join(verify_generation(tmp_path, "tskx", "g0001").failures)

def test_missing_dependency_fails_only_when_complete(tmp_path):
    # complete=true + 依赖缺失 -> 失败
    _published(tmp_path, complete=True, depends=("missing",))
    assert "依赖" in " ".join(verify_generation(tmp_path, "tskx", "g0001").failures)

def test_incomplete_entry_with_missing_dependency_is_allowed_but_reported(tmp_path):
    # complete=false + 依赖缺失 -> 不算失败,但必须出现在报告中(不可播)
    _published(tmp_path, complete=False, depends=("missing",))
    r = verify_generation(tmp_path, "tskx", "g0001")
    assert r.ok and any("不可播" in w for w in r.warnings)


def test_incomplete_entry_with_closure_issue_reports_issue(tmp_path):
    w = GenerationWriter(tmp_path, "tskx", "g0001")
    f = w.add_file("bg", "texture", "x.png", b"data")
    w.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry(
            "k", "bg", "g", [], [f], [], [], False, {}, ["unresolved:x.bundle"]
        )],
    )
    assert w.verify_staging().ok
    w.publish()

    report = verify_generation(tmp_path, "tskx", "g0001")
    assert report.ok and any("unresolved:x.bundle" in warning for warning in report.warnings)
