"""脱敏诊断数据与内存 zip 的用例。"""

import json
import zipfile
from datetime import datetime, timezone
from io import BytesIO

import pytest

from host.diagnostics import build_diagnostics, build_diagnostics_zip, sanitize_text


def test_sanitize_text_redacts_paths_ips_and_credentials():
    """脱敏覆盖主目录、库根、非回环 IPv4、Bearer 与常见键值凭据。"""
    text = (
        r"home=C:\Users\Alice library=C:\Users\Alice\Vault lan=192.168.1.8 public=8.8.8.8 "
        r"loopback=127.0.0.1 Authorization: Bearer abc.def token=tok api_key=key "
        r"password=pass secret=hidden"
    )

    got = sanitize_text(
        text,
        library_root=r"C:\Users\Alice\Vault",
        home=r"C:\Users\Alice",
    )

    assert r"home=%USERPROFILE%" in got
    assert "library=<library>" in got
    assert "192.168.1.8" not in got and "8.8.8.8" not in got
    assert "127.0.0.1" in got
    assert "Authorization: Bearer [redacted]" in got
    assert "token=[redacted]" in got
    assert "api_key=[redacted]" in got
    assert "password=[redacted]" in got
    assert "secret=[redacted]" in got


def test_build_diagnostics_handles_empty_library_and_trims_task_history(tmp_path):
    """空库保持可导出，任务历史仅保留最新五十条且日志最多三百行。"""
    tasks = [
        {
            "id": f"task-{index}",
            "game": "tskx",
            "state": "failed",
            "error": f"error-{index}",
            "started_at": "2026-11-10T00:00:00Z",
            "ended_at": "2026-11-10T00:00:01Z",
            "scope": {"ignored": True},
        }
        for index in range(52)
    ]
    diagnostics = build_diagnostics(
        tmp_path / "empty-library",
        task_history=tasks,
        log_lines=[f"line-{index}" for index in range(301)],
        now=datetime(2026, 11, 10, tzinfo=timezone.utc),
    )

    assert diagnostics["schema"] == 1
    assert diagnostics["app"]["version"]
    assert diagnostics["generatedAt"] == "2026-11-10T00:00:00Z"
    assert diagnostics["library"]["games"] == []
    assert [task["id"] for task in diagnostics["tasks"]] == [
        f"task-{index}" for index in range(2, 52)
    ]
    assert set(diagnostics["tasks"][0]) == {
        "id", "game", "scope", "state", "progress", "error", "errorLength",
        "errorTruncated", "started_at", "ended_at", "logTail",
    }
    assert len(diagnostics["logs"]) == 301
    assert diagnostics["logs"][0] == "line-0"


def test_build_diagnostics_zip_contains_three_entries_without_writing(tmp_path):
    """zip 在内存生成，包含 JSON、主日志与说明文件三个固定条目。"""
    library = tmp_path / "library"
    library.mkdir()
    (library / "manifest.json").write_text(
        json.dumps({
            "schema": 1,
            "tool_version": "4.5.6",
            "generated_at": "2026-11-09T00:00:00Z",
            "games": [{
                "id": "tskx",
                "generation": "g0001",
                "path": "tskx",
                "source_asset_version": "v1",
                "entry_count": 7,
                "complete": True,
            }],
        }),
        encoding="utf-8",
    )
    before = set(tmp_path.iterdir())

    archive = build_diagnostics_zip(
        library,
        log_lines=["service started"],
        now=datetime(2026, 11, 10, 1, 2, 3, tzinfo=timezone.utc),
    )

    with zipfile.ZipFile(BytesIO(archive)) as bundle:
        assert set(bundle.namelist()) == {
            "diagnostics.json", "logs/liovault.log", "README.txt"
        }
        diagnostics = json.loads(bundle.read("diagnostics.json"))
        assert diagnostics["library"] == {
            "schema": 1,
            "toolVersion": "4.5.6",
            "games": [{
                "id": "tskx",
                "generation": "g0001",
                "entryCount": 7,
                "complete": True,
            }],
        }
        assert bundle.read("logs/liovault.log").decode("utf-8") == "service started\n"
        assert bundle.read("README.txt")
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize("count,expected", [(0, 0), (49, 49), (50, 50), (51, 50)])
def test_build_diagnostics_task_limit_boundaries(tmp_path, count, expected):
    """任务历史在上限前、上限处与上限后均保留正确数量。"""
    diagnostics = build_diagnostics(
        tmp_path,
        task_history=[{"id": str(index)} for index in range(count)],
    )
    assert len(diagnostics["tasks"]) == expected


@pytest.mark.parametrize("count,expected", [(0, 0), (999, 999), (1000, 1000), (1001, 1000)])
def test_build_diagnostics_log_limit_boundaries(tmp_path, count, expected):
    """日志行在上限前、上限处与上限后均保留正确数量。"""
    diagnostics = build_diagnostics(
        tmp_path,
        log_lines=[str(index) for index in range(count)],
    )
    assert len(diagnostics["logs"]) == expected


def test_build_diagnostics_task_error_truncated_and_log_tail_attached(tmp_path):
    """超长错误只留头部并记全长,任务日志尾巴按 id 附到对应任务。"""
    long_error = "失败原因" + "x" * 5000
    diagnostics = build_diagnostics(
        tmp_path,
        task_history=[
            {
                "id": "task-long",
                "game": "dotabyss",
                "state": "failed",
                "scope": {"action": "update"},
                "progress": {"phase": "export", "percent": 88},
                "error": long_error,
            },
            {"id": "task-short", "game": "dotabyss", "state": "failed", "error": "短错误"},
        ],
        task_logs={"task-long": ["边下边导出完成:4663/4663 条"]},
    )

    long_task, short_task = diagnostics["tasks"]
    assert long_task["errorTruncated"] is True
    assert long_task["errorLength"] == len(long_error)
    assert long_task["error"].startswith("失败原因")
    assert len(long_task["error"]) == 2000
    assert long_task["scope"] == {"action": "update"}
    assert long_task["progress"] == {"phase": "export", "percent": 88}
    assert long_task["logTail"] == ["边下边导出完成:4663/4663 条"]
    assert short_task["errorTruncated"] is False
    assert short_task["error"] == "短错误"
    assert short_task["logTail"] == []
    assert diagnostics["app"]["layout"] in {"source", "onefile", "onedir"}
    assert "version" in diagnostics["app"]
