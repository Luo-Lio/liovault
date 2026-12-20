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


def _index_entries(library: Path) -> dict[str, dict[str, Any]]:
    """读取当前激活索引,按 key 返回条目。"""
    manifest = read_manifest(library)
    assert manifest is not None
    index = json.loads(
        active_index_path(library, "demo", manifest=manifest).read_text(encoding="utf-8")
    )
    return {item["key"]: item for item in index["entries"]}


def _package_overlay(
    package: Path, entries: list[dict[str, Any]], generation: str = "g0001"
) -> None:
    """在资源包里写一份增量观看清单。"""
    _json(
        package / "derived" / "view" / "overlay.json",
        {
            "schema": 1,
            "game": "demo",
            "generation": generation,
            "entries": entries,
        },
    )


def _overlay_entry(
    key: str, relative: str, *, role: str = "text", tags: list[str] | None = None
) -> dict[str, Any]:
    """构造一条只有路径与角色的增量条目(与按需下载写出的形状一致)。"""
    return {
        "key": key,
        "kind": "voice",
        "group": "hello",
        "tags": tags or [],
        "files": [{"role": role, "path": relative}],
    }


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


class _InferModule(_FakeModule):
    """额外提供无索引包的文件推断能力。"""

    def import_infer_entries(
        self, reader: Any, files: list[dict[str, Any]], local_index: Any, local_docs: Any
    ) -> tuple[list[Any], list[str]]:
        """把音频文件收成一条推断条目,其余文件跳过并记警告。"""
        from core.library.schema import IndexEntry, LibraryFile

        entries = []
        warnings = []
        for item in files:
            if not item["path"].endswith(".m4a"):
                warnings.append(f"无法推断: {item['path']}")
                continue
            entries.append(IndexEntry(
                key=f"Inferred/{item['path']}",
                kind="voice",
                group="inferred",
                tags=[],
                files=[LibraryFile(item["path"], "audio", item["bytes"], item["sha256"])],
                source_bundles=[],
                depends_on=[],
                complete=True,
                ext={},
            ))
        return entries, warnings


def _bare_package(root: Path, files: dict[str, bytes]) -> Path:
    """构造没有代际索引、只有资源文件与目录文档的资源包。"""
    package = root / "bare"
    for relative, content in files.items():
        target = package.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    _json(
        package / "derived" / "catalog.json",
        {"schema": 1, "game": "demo", "generation": "g0001", "source": SOURCE, "characters": []},
    )
    return package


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


def test_import_carries_package_view_overlay_entries(tmp_path):
    """按需下载的增量条目随包导入,文件记录按包内实际内容补齐。"""
    package, _entry = _package(tmp_path)
    content = b"voice bytes"
    target = package / "assets" / "voice.txt"
    target.write_bytes(content)
    _package_overlay(package, [_overlay_entry("Assets/voice.txt", "assets/voice.txt")])
    library = tmp_path / "library"

    run_import_task(
        library_root=library, payload=_payload(package), module=_FakeModule()
    )

    entries = _index_entries(library)
    assert "Assets/voice.txt" in entries
    files = entries["Assets/voice.txt"]["files"]
    assert files[0]["path"] == "assets/voice.txt"
    assert files[0]["bytes"] == len(content)
    assert files[0]["sha256"] == hashlib.sha256(content).hexdigest()
    assert (library / "demo" / "assets" / "voice.txt").read_bytes() == content


def test_import_overlay_merges_files_for_same_key(tmp_path):
    """增量条目与索引同 key 时保留索引记录并追加新文件。"""
    package, _entry = _package(tmp_path)
    extra = b"extra bytes"
    (package / "assets" / "extra.txt").write_bytes(extra)
    _package_overlay(
        package,
        [_overlay_entry("Assets/hello.txt", "assets/extra.txt")],
    )
    library = tmp_path / "library"

    run_import_task(
        library_root=library, payload=_payload(package), module=_FakeModule()
    )

    files = _index_entries(library)["Assets/hello.txt"]["files"]
    assert [item["path"] for item in files] == ["assets/hello.txt", "assets/extra.txt"]


def test_import_overlay_skips_missing_file_with_warning(tmp_path):
    """增量条目引用的文件不在包里时跳过该条,导入继续。"""
    package, _entry = _package(tmp_path)
    _package_overlay(package, [_overlay_entry("Assets/gone.txt", "assets/gone.txt")])
    messages = []

    run_import_task(
        library_root=tmp_path / "library",
        payload=_payload(package),
        module=_FakeModule(),
        on_progress=messages.append,
    )

    assert "Assets/gone.txt" not in _index_keys(tmp_path / "library")
    assert any("增量条目文件不在包内" in (event.message or "") for event in messages)


def test_import_overlay_generation_mismatch_still_imports(tmp_path):
    """增量清单代际与包索引不一致时只警告,条目照常导入。"""
    package, _entry = _package(tmp_path)
    (package / "assets" / "voice.txt").write_bytes(b"v")
    _package_overlay(
        package,
        [_overlay_entry("Assets/voice.txt", "assets/voice.txt")],
        generation="g0009",
    )
    messages = []

    run_import_task(
        library_root=tmp_path / "library",
        payload=_payload(package),
        module=_FakeModule(),
        on_progress=messages.append,
    )

    assert "Assets/voice.txt" in _index_keys(tmp_path / "library")
    assert any("代际 g0009" in (event.message or "") for event in messages)


def test_scan_counts_package_view_overlay_entries(tmp_path):
    """扫描把增量条目算进条目数,导入向导才能选中它们。"""
    package, _entry = _package(tmp_path)
    (package / "assets" / "voice.txt").write_bytes(b"v")
    _package_overlay(package, [_overlay_entry("Assets/voice.txt", "assets/voice.txt")])

    document = scan_package(
        tmp_path / "library", "demo", str(package), module=_FakeModule()
    )

    assert document["entryCount"] == 2


def test_import_indexless_package_recovers_files_from_local_index(tmp_path):
    """无索引旧包按本机索引的文件表还原条目并发布新代际。"""
    package, _entry = _package(tmp_path)
    library = tmp_path / "library"
    first = run_import_task(
        library_root=library, payload=_payload(package), module=_FakeModule()
    )
    bare = _bare_package(tmp_path, {"assets/hello.txt": b"hello"})

    second = run_import_task(
        library_root=library, payload=_payload(bare), module=_FakeModule()
    )

    assert second != first
    entries = _index_entries(library)
    assert entries["Assets/hello.txt"]["files"][0]["path"] == "assets/hello.txt"
    assert entries["Assets/hello.txt"]["files"][0]["bytes"] == len(b"hello")


def test_import_indexless_package_uses_plugin_inference(tmp_path):
    """无法归属的文件交给插件的文件推断能力。"""
    package, _entry = _package(tmp_path)
    library = tmp_path / "library"
    run_import_task(library_root=library, payload=_payload(package), module=_FakeModule())
    bare = _bare_package(tmp_path, {"assets/voice/x.m4a": b"abc"})

    run_import_task(library_root=library, payload=_payload(bare), module=_InferModule())

    entries = _index_entries(library)
    assert "Inferred/assets/voice/x.m4a" in entries
    assert entries["Inferred/assets/voice/x.m4a"]["files"][0]["sha256"] == hashlib.sha256(b"abc").hexdigest()


def test_import_indexless_package_reports_unmatched_without_inference(tmp_path):
    """插件没有推断能力时,无法归属的文件只记警告,其余照常导入。"""
    package, _entry = _package(tmp_path)
    library = tmp_path / "library"
    run_import_task(library_root=library, payload=_payload(package), module=_FakeModule())
    bare = _bare_package(
        tmp_path,
        {"assets/hello.txt": b"hello", "assets/unknown/aa/odd.bin": b"??"},
    )
    messages = []

    run_import_task(
        library_root=library,
        payload=_payload(bare),
        module=_FakeModule(),
        on_progress=messages.append,
    )

    assert "Assets/hello.txt" in _index_keys(library)
    assert any("个文件无法归属到条目" in (event.message or "") for event in messages)


def test_import_indexless_package_requires_local_generation(tmp_path):
    """空库没有来源身份,无索引包不能导入。"""
    bare = _bare_package(tmp_path, {"assets/hello.txt": b"hello"})

    with pytest.raises(PackageError, match="无法确定来源身份"):
        run_import_task(
            library_root=tmp_path / "library", payload=_payload(bare), module=_FakeModule()
        )
