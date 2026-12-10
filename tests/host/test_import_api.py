"""本机资源包导入辅助接口的 HTTP 行为。"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from collector.tasks import TaskManager
from host.path_picker import pick_path
from host.server import LibraryHost, _RequestHandler
from tests.fake_plugins import plugin_manager
from tests.helpers import get, post


def _stub_runner(payload, on_progress, should_cancel):
    return "g0001"


@pytest.fixture
def import_host(tmp_path, repo_root):
    picked = []

    def pick_path(kind):
        picked.append(kind)
        return "C:/packages/chosen.zip" if kind == "zip" else "C:/packages/folder"

    host = LibraryHost(
        tmp_path / "library",
        repo_root / "viewer",
        games_root=repo_root / "games",
        tasks=TaskManager(_stub_runner),
        allowed_games={"dotabyss", "tskx", "aoharu"},
        pick_path_fn=pick_path,
        plugins=plugin_manager(),
    )
    host.start()
    try:
        yield host
    finally:
        host.stop()


def _package(root: Path) -> Path:
    package = root / "package"
    (package / "index").mkdir(parents=True)
    (package / "derived").mkdir()
    index = {
        "schema": 1,
        "game": "dotabyss",
        "generation": "g0001",
        "source": {"asset_version": "v1", "catalog_hash": "a" * 64},
        "entries": [],
    }
    catalog = {
        "schema": 1,
        "game": "dotabyss",
        "generation": "g0001",
        "source": index["source"],
        "source_mode": "offline_snapshot",
        "characters": [],
        "stories": [],
        "roster": [],
        "ui": None,
        "live2d": {},
    }
    (package / "index" / "g0001.json").write_text(json.dumps(index), encoding="utf-8")
    (package / "derived" / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
    return package


def test_import_scan_returns_document_for_local_client(import_host, tmp_path):
    package = _package(tmp_path)

    response = post(import_host, "/api/import/scan", {"game": "dotabyss", "path": str(package)})

    assert response.status == 200
    document = json.loads(response.body)
    assert document["ok"] is True
    assert document["game"] == "dotabyss"
    assert document["generation"] == "g0001"


def test_import_scan_rejects_nonlocal_client(import_host, tmp_path, monkeypatch):
    package = _package(tmp_path)
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)

    response = post(import_host, "/api/import/scan", {"game": "dotabyss", "path": str(package)})

    assert response.status == 403
    assert "远程访问只允许查看资源" in response.body.decode("utf-8")


@pytest.mark.parametrize(
    "kind,expected_path",
    [("zip", "C:/packages/chosen.zip"), ("directory", "C:/packages/folder")],
)
def test_import_pick_returns_selected_path(import_host, kind, expected_path):
    response = post(import_host, "/api/import/pick", {"kind": kind})

    assert response.status == 200
    assert json.loads(response.body) == {"ok": True, "path": expected_path}


def test_import_pick_returns_empty_path_when_user_cancels(import_host):
    import_host.pick_path_fn = lambda _kind: ""

    response = post(import_host, "/api/import/pick", {"kind": "zip"})

    assert response.status == 200
    assert json.loads(response.body) == {"ok": True, "path": ""}


def test_import_pick_rejects_nonlocal_client(import_host, monkeypatch):
    monkeypatch.setattr(_RequestHandler, "_client_is_local", lambda self: False)
    monkeypatch.setattr(_RequestHandler, "_request_authenticated", lambda self: True)

    response = post(import_host, "/api/import/pick", {"kind": "zip"})

    assert response.status == 403
    assert "远程访问只允许查看资源" in response.body.decode("utf-8")


@pytest.mark.parametrize("payload", [{}, {"kind": "bad"}, {"kind": "zip", "extra": True}])
def test_import_pick_rejects_missing_or_invalid_kind(import_host, payload):
    response = post(import_host, "/api/import/pick", payload)

    assert response.status == 400


def test_import_pick_returns_service_unavailable_when_unconfigured_or_failed(import_host):
    import_host.pick_path_fn = None
    unconfigured = post(import_host, "/api/import/pick", {"kind": "zip"})
    assert unconfigured.status == 503
    assert "未装配" in unconfigured.body.decode("utf-8")

    def fail(_kind):
        raise RuntimeError("对话框初始化失败")

    import_host.pick_path_fn = fail
    failed = post(import_host, "/api/import/pick", {"kind": "directory"})
    assert failed.status == 503
    assert "对话框初始化失败" in failed.body.decode("utf-8")


@pytest.mark.parametrize("kind", ["zip", "directory"])
def test_native_path_picker_uses_requested_dialog_and_cleans_up(monkeypatch, kind):
    calls = []

    class FakeRoot:
        def withdraw(self):
            calls.append("withdraw")

        def attributes(self, name, value):
            calls.append(("attributes", name, value))

        def update(self):
            calls.append("update")

        def destroy(self):
            calls.append("destroy")

    def askopenfilename(**kwargs):
        calls.append(("open", kwargs))
        return "C:/selected.zip"

    def askdirectory(**kwargs):
        calls.append(("directory", kwargs))
        return "C:/selected-folder"

    tkinter = types.ModuleType("tkinter")
    tkinter.Tk = FakeRoot
    filedialog = types.ModuleType("tkinter.filedialog")
    filedialog.askopenfilename = askopenfilename
    filedialog.askdirectory = askdirectory
    tkinter.filedialog = filedialog
    monkeypatch.setitem(sys.modules, "tkinter", tkinter)
    monkeypatch.setitem(sys.modules, "tkinter.filedialog", filedialog)

    selected = pick_path(kind)

    assert selected == ("C:/selected.zip" if kind == "zip" else "C:/selected-folder")
    assert calls[:3] == [
        "withdraw",
        ("attributes", "-topmost", True),
        "update",
    ]
    assert calls[-1] == "destroy"
    if kind == "zip":
        options = next(call[1] for call in calls if isinstance(call, tuple) and call[0] == "open")
        assert "*.zip" in str(options["filetypes"])
        assert "ZIP" in options["title"]
    else:
        options = next(call[1] for call in calls if isinstance(call, tuple) and call[0] == "directory")
        assert options["mustexist"] is True
        assert "目录" in options["title"]


def test_native_path_picker_rejects_unknown_kind_without_loading_tkinter():
    with pytest.raises(ValueError, match="kind"):
        pick_path("other")


def test_import_scan_rejects_unknown_game_and_bad_path(import_host, tmp_path):
    package = _package(tmp_path)
    wrong_package = post(import_host, "/api/import/scan", {"game": "tskx", "path": str(package)})
    unknown = post(import_host, "/api/import/scan", {"game": "wat", "path": str(package)})
    bad_path = post(import_host, "/api/import/scan", {"game": "dotabyss", "path": "relative"})

    assert wrong_package.status == 400
    assert "book.json" in wrong_package.body.decode("utf-8")
    assert unknown.status == 400
    assert "已注册游戏" in unknown.body.decode("utf-8")
    assert bad_path.status == 400


def test_import_task_submission_accepts_tskx_selection(import_host, tmp_path):
    response = post(import_host, "/api/tasks", {
        "game": "tskx",
        "action": "import",
        "package_path": str(tmp_path / "pkg.zip"),
        "import_selection": {
            "characters": [{"id": "1001001", "categories": ["sprites", "story"]}],
            "story_groups": ["event", "main"],
            "ui": False,
        },
        "delete_package": False,
    })

    assert response.status == 202
    task_id = json.loads(response.body)["id"]
    tasks = json.loads(get(import_host, "/api/tasks").body)["tasks"]
    task = next(doc for doc in tasks if doc["id"] == task_id)
    assert task["game"] == "tskx"
    assert task["scope"]["import_selection"] == {
        "characters": [{"id": "1001001", "categories": ["sprites", "story"]}],
        "story_groups": ["main", "event"],
        "ui": False,
    }


def test_import_task_submission_returns_202_with_normalized_scope(import_host, tmp_path):
    """导入走既有任务队列:202 + 归一化 scope(去空白、合并重复分类)。"""
    response = post(import_host, "/api/tasks", {
        "game": "dotabyss",
        "action": "import",
        "package_path": "  " + str(tmp_path / "pkg.zip") + "  ",
        "import_selection": {
            "characters": [
                {"id": "1001", "categories": ["voice", "story"]},
                {"id": "1001", "categories": ["story", "r18"]},
            ],
            "story_groups": ["side", "main", "side"],
            "ui": True,
        },
        "delete_package": True,
    })

    assert response.status == 202
    task_id = json.loads(response.body)["id"]
    tasks = json.loads(get(import_host, "/api/tasks").body)["tasks"]
    task = next(doc for doc in tasks if doc["id"] == task_id)
    assert task["game"] == "dotabyss"
    assert task["scope"] == {
        "action": "import",
        "package_path": str(tmp_path / "pkg.zip"),
        "import_selection": {
            "characters": [{"id": "1001", "categories": ["voice", "story", "r18"]}],
            "story_groups": ["main", "side"],
            "ui": True,
        },
        "delete_package": True,
    }


def test_import_task_submission_rejects_bad_payload(import_host, tmp_path):
    """未知游戏、跨游戏分类、空选择与混入采集字段都在 400 阶段拒绝。"""
    base = {
        "action": "import",
        "package_path": str(tmp_path / "pkg.zip"),
        "import_selection": {
            "characters": [{"id": "1", "categories": ["voice"]}],
            "story_groups": [],
            "ui": False,
        },
    }
    for payload in (
        {"game": "wat", **base},
        {"game": "tskx", **base, "import_selection": {
            "characters": [{"id": "1", "categories": ["r18"]}],
            "story_groups": [],
            "ui": False,
        }},
        {"game": "aoharu", **base, "import_selection": {
            "characters": [{"id": "yui", "categories": ["story"]}],
            "story_groups": ["main"],
            "ui": False,
        }},
        {"game": "dotabyss", **base, "import_selection": {
            "characters": [], "story_groups": [], "ui": False,
        }},
        {"game": "dotabyss", **base, "import_selection": {
            "characters": [], "story_groups": ["unknown"], "ui": False,
        }},
        {"game": "dotabyss", **base, "import_selection": {
            "characters": [], "public": True,
        }},
        {"game": "dotabyss", **base, "limit": 0},
    ):
        assert post(import_host, "/api/tasks", payload).status == 400
