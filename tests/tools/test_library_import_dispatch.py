"""主程序资源包导入流程的能力分派测试。

这里只验证主程序自己的编排：导入契约、包读取、能力调用与代际发布。各游戏的
分类、展开与派生重建由插件仓自己的测试覆盖；本文件用最小假模块保证主程序不
再依赖任何具体游戏包。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from core.library.import_profile import ImportProfile
from core.library.layout import active_index_path
from core.library.manifest import read_manifest
from tools.library_import import PackageError, run_import_task, scan_package

SOURCE = {"asset_version": "v1", "catalog_hash": "a" * 64}


class _FakeModule:
    """只提供导入能力的最小游戏模块。"""

    def __init__(self, *, with_load: bool = True) -> None:
        """配置是否声明 ``import_load``。"""
        self._with_load = with_load

    def import_profile(self) -> ImportProfile:
        """返回单分类、单文件包的导入契约。"""
        return ImportProfile(
            game="demo",
            categories=("voice",),
            story_groups=(),
            supports_ui=False,
            package_files=(("catalog", "derived/catalog.json"),),
            view_shards=False,
        )

    def import_load(
        self, reader: Any, index: Any, catalog: Any
    ) -> dict[str, Any]:
        """返回包内 catalog。"""
        return {"catalog": catalog}

    def import_scan(
        self, reader: Any, index: Any, docs: dict[str, Any]
    ) -> dict[str, Any]:
        """返回固定扫描概要。"""
        return {"characters": [{"id": "c1", "categories": ["voice"]}]}

    def import_select(
        self,
        reader: Any,
        index: Any,
        docs: dict[str, Any],
        selection: Any,
        story_groups: Any,
        ui: bool,
    ) -> tuple[list[Any], dict[str, bytes], list[str], list[str]]:
        """选中包内全部条目。"""
        return list(index.entries), {}, [], []

    def import_derive(
        self,
        final_index: Any,
        docs: Any,
        local_index: Any,
        local_docs: Any,
        selection: Any,
        staged_paths: Any,
        library_root: Path,
        generation: str,
        source: Any,
    ) -> dict[str, bytes]:
        """不生成额外派生文件。"""
        return {}


class _NoLoadModule(_FakeModule):
    """声明导入契约但缺少 ``import_load`` 的模块。"""

    def __init__(self) -> None:
        """关闭 ``import_load`` 能力。"""
        super().__init__(with_load=False)

    import_load = None  # type: ignore[assignment]


def _json(path: Path, document: dict[str, Any]) -> None:
    """写入 UTF-8 JSON 并建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")


def _package(root: Path) -> tuple[Path, dict[str, Any]]:
    """构造只有一条资源的最小资源包。"""
    package = root / "package"
    content = b"hello"
    digest = hashlib.sha256(content).hexdigest()
    entry = {
        "key": "Assets/hello.txt",
        "kind": "voice",
        "group": "hello",
        "tags": [],
        "files": [
            {
                "path": "assets/hello.txt",
                "role": "text",
                "bytes": len(content),
                "sha256": digest,
            }
        ],
        "source_bundles": [],
        "depends_on": [],
        "complete": True,
        "ext": {},
        "closure_issues": [],
    }
    index = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": SOURCE,
        "entries": [entry],
    }
    catalog = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": SOURCE,
        "characters": [],
    }
    _json(package / "index" / "g0001.json", index)
    _json(package / "derived" / "catalog.json", catalog)
    (package / "assets").mkdir(parents=True)
    (package / "assets" / "hello.txt").write_bytes(content)
    return package, entry


def _multi_package(root: Path, specs: list[tuple[str, bytes]]) -> Path:
    """构造含多条固定路径条目的资源包,每条一个文件。"""
    package = root / "package"
    entries = []
    for relative, content in specs:
        entries.append({
            "key": relative,
            "kind": "other",
            "group": "g",
            "tags": [],
            "files": [{
                "path": relative,
                "role": "text",
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }],
            "source_bundles": [],
            "depends_on": [],
            "complete": True,
            "ext": {},
            "closure_issues": [],
        })
        target = package.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    index = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": SOURCE,
        "entries": entries,
    }
    catalog = {
        "schema": 1,
        "game": "demo",
        "generation": "g0001",
        "source": SOURCE,
        "characters": [],
    }
    _json(package / "index" / "g0001.json", index)
    _json(package / "derived" / "catalog.json", catalog)
    return package


def _index_keys(library: Path) -> list[str]:
    """读取当前激活索引的条目 key。"""
    manifest = read_manifest(library)
    assert manifest is not None
    index = json.loads(
        active_index_path(library, "demo", manifest=manifest).read_text(encoding="utf-8")
    )
    return [item["key"] for item in index["entries"]]


def _payload(package: Path) -> dict[str, Any]:
    """构造最小的导入任务 payload。"""
    return {
        "game": "demo",
        "action": "import",
        "package_path": str(package),
        "import_selection": {
            "characters": [{"id": "c1", "categories": ["voice"]}],
            "story_groups": [],
            "ui": False,
        },
        "delete_package": False,
    }


def test_scan_uses_module_import_profile_and_scan_capability(tmp_path):
    """扫描按插件契约定位包根，并调用插件扫描能力。"""
    package, _entry = _package(tmp_path)
    document = scan_package(tmp_path / "library", "demo", str(package), module=_FakeModule())

    assert document["ok"] is True
    assert document["game"] == "demo"
    assert document["generation"] == "g0001"
    assert document["characters"] == [{"id": "c1", "categories": ["voice"]}]


def test_import_publishes_selected_entries_with_module_capabilities(tmp_path):
    """导入按能力分派复制选中资产并发布新代际。"""
    package, entry = _package(tmp_path)
    library = tmp_path / "library"

    generation = run_import_task(
        library_root=library,
        payload=_payload(package),
        module=_FakeModule(),
    )

    assert generation == "g0001"
    manifest = read_manifest(library)
    assert manifest is not None
    assert [game.id for game in manifest.games] == ["demo"]
    index_path = active_index_path(library, "demo", manifest=manifest)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    assert [item["key"] for item in index["entries"]] == [entry["key"]]
    assert (library / "demo" / "assets" / "hello.txt").read_bytes() == b"hello"


def test_import_retargets_view_overlay_to_new_generation(tmp_path):
    """导入发布新代际后,增量观看清单的代际号要跟过去。"""
    package, _entry = _package(tmp_path)
    library = tmp_path / "library"
    first = run_import_task(
        library_root=library, payload=_payload(package), module=_FakeModule()
    )
    overlay = library / "demo" / "derived" / "view" / "overlay.json"
    _json(overlay, {"schema": 1, "game": "demo", "generation": first, "entries": []})

    second = run_import_task(
        library_root=library, payload=_payload(package), module=_FakeModule()
    )

    assert second != first
    document = json.loads(overlay.read_text(encoding="utf-8"))
    assert document["generation"] == second


def test_import_skips_conflicting_fixed_path_and_keeps_local(tmp_path):
    """固定路径已存在且内容不同:跳过该条目,保留本地文件,其余照常导入。"""
    package = _multi_package(
        tmp_path,
        [
            ("story/1001.json", b"package version"),
            ("assets/other/aaaaaaaa/other.txt", b"other"),
        ],
    )
    library = tmp_path / "library"
    local = library / "demo" / "story" / "1001.json"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"local version")
    messages = []

    generation = run_import_task(
        library_root=library,
        payload=_payload(package),
        module=_FakeModule(),
        on_progress=messages.append,
    )

    assert generation == "g0001"
    assert local.read_bytes() == b"local version"
    assert (
        library / "demo" / "assets" / "other" / "aaaaaaaa" / "other.txt"
    ).read_bytes() == b"other"
    keys = _index_keys(library)
    assert "story/1001.json" not in keys
    assert "assets/other/aaaaaaaa/other.txt" in keys
    assert any("跳过冲突文件" in (event.message or "") for event in messages)


def test_import_reuses_identical_fixed_path(tmp_path):
    """固定路径内容一致:正常复用,不产生冲突警告。"""
    package = _multi_package(tmp_path, [("story/1001.json", b"same")])
    library = tmp_path / "library"
    local = library / "demo" / "story" / "1001.json"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"same")
    messages = []

    run_import_task(
        library_root=library,
        payload=_payload(package),
        module=_FakeModule(),
        on_progress=messages.append,
    )

    assert local.read_bytes() == b"same"
    assert "story/1001.json" in _index_keys(library)
    assert not any("冲突" in (event.message or "") for event in messages)


def test_import_fails_when_every_fixed_path_conflicts(tmp_path):
    """全部选中文件都冲突:给出冲突路径,而不是笼统的失败。"""
    package = _multi_package(tmp_path, [("story/1001.json", b"package version")])
    library = tmp_path / "library"
    local = library / "demo" / "story" / "1001.json"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"local version")

    with pytest.raises(PackageError, match="内容不同"):
        run_import_task(
            library_root=library, payload=_payload(package), module=_FakeModule()
        )


def test_import_reports_missing_capability(tmp_path):
    """插件声明导入契约但缺关键能力时给出可读错误。"""
    package, _entry = _package(tmp_path)

    with pytest.raises(PackageError, match="import_load"):
        run_import_task(
            library_root=tmp_path / "library",
            payload=_payload(package),
            module=_NoLoadModule(),
        )
