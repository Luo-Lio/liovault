import json

from core.library.report import write_coverage_report


def test_report_lists_everything(tmp_path):
    p = write_coverage_report(tmp_path / "reports" / "coverage.json", "tskx", "g0001",
                              ["weirdsec"], ["video"], ["a/b.png: 未找到"], 42, ["k1"],
                              ["unresolved:a.bundle"])
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["unknown_sections"] == ["weirdsec"] and doc["unimplemented_roles"] == ["video"]
    assert doc["export_failures"] == ["a/b.png: 未找到"] and doc["skipped_keys"] == 42
    assert doc["not_playable"] == ["k1"]
    assert doc["unresolved_closures"] == ["unresolved:a.bundle"]

def test_report_with_empty_lists_is_valid(tmp_path):
    p = write_coverage_report(tmp_path / "c.json", "tskx", "g0001", [], [], [], 0, [])
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["unknown_sections"] == [] and doc["unresolved_closures"] == []   # 省略时默认空


def test_offline_snapshot_source_mode_is_explicit_in_coverage_report(tmp_path):
    p = write_coverage_report(
        tmp_path / "dotabyss.json", "dotabyss", "g0001", [], [], [], 0, [],
        source_mode="offline_snapshot",
    )
    doc = json.loads(p.read_text(encoding="utf-8"))
    assert doc["source_mode"] == "offline_snapshot"
