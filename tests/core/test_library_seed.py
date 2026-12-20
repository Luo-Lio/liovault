"""插件目录快照发布：文件校验、清单标记与不覆盖既有代际。"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from core.library import manifest, seed
from core.library.schema import GenerationIndex


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, document: dict) -> bytes:
    data = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def _seed_tree(tmp_path: Path, *, game: str = "tskx", generation: str = "g0007") -> Path:
    """构造一份最小但自洽的插件快照。"""
    root = tmp_path / "seed"
    asset = b"png-bytes"
    asset_path = "assets/icon/ab/cd.png"
    index = {
        "schema": 1,
        "game": game,
        "generation": generation,
        "source": {"asset_version": "v1", "catalog_hash": "catalog-hash"},
        "entries": [
            {
                "key": "Assets/Icon/a.png",
                "kind": "icon",
                "group": "a",
                "tags": [],
                "files": [
                    {
                        "path": asset_path,
                        "role": "texture",
                        "bytes": len(asset),
                        "sha256": _digest(asset),
                    }
                ],
                "source_bundles": [],
                "depends_on": [],
                "complete": False,
                "ext": {},
            },
            {
                "key": "story/a",
                "kind": "story",
                "group": "a",
                "tags": [],
                "files": [],
                "source_bundles": [],
                "depends_on": ["Assets/Icon/a.png"],
                "complete": False,
                "ext": {},
            },
        ],
    }
    index_data = _write_json(root / "index.json", index)
    derived = b'{"schema":1,"game":"tskx"}'
    (root / "derived").mkdir(parents=True)
    (root / "derived" / "book.json").write_bytes(derived)
    (root / "assets" / "icon" / "ab").mkdir(parents=True)
    (root / "assets" / "icon" / "ab" / "cd.png").write_bytes(asset)
    download = json.dumps(
        {"schema": 1, "game": game, "source_asset_version": "v1", "entries": []},
        separators=(",", ":"),
    ).encode("utf-8")
    compressed = gzip.compress(download)
    (root / "download").mkdir()
    (root / "download" / "index.json.gz").write_bytes(compressed)
    descriptor = {
        "schema": 1,
        "game": game,
        "generation": generation,
        "source": {"asset_version": "v1", "catalog_hash": "catalog-hash"},
        "index": "index.json",
        "entry_count": 2,
        "files": [
            {"path": "index.json", "bytes": len(index_data), "sha256": _digest(index_data)},
            {"path": "derived/book.json", "bytes": len(derived), "sha256": _digest(derived)},
            {"path": asset_path, "bytes": len(asset), "sha256": _digest(asset)},
        ],
        "download": {
            "path": "download/index.json.gz",
            "bytes": len(compressed),
            "sha256": _digest(compressed),
            "encoding": "gzip",
        },
    }
    _write_json(root / "seed.json", descriptor)
    return root


def test_publish_seed_writes_metadata_generation(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    download_index = tmp_path / "data" / "index" / "tskx.download.json"

    result = seed.publish_seed(
        library,
        "tskx",
        seed_root,
        download_index_path=download_index,
    )

    assert result.status == "published"
    assert (result.generation, result.entries) == ("g0007", 2)
    current = manifest.read_manifest(library)
    assert current is not None
    assert len(current.games) == 1
    entry = current.games[0]
    assert (entry.id, entry.generation, entry.metadata) == ("tskx", "g0007", True)
    assert entry.complete is False
    assert (library / "tskx" / "index" / "g0007.json").is_file()
    assert (library / "tskx" / "derived" / "book.json").read_bytes().startswith(b'{"schema"')
    assert (library / "tskx" / "assets" / "icon" / "ab" / "cd.png").read_bytes() == b"png-bytes"
    assert json.loads(download_index.read_text(encoding="utf-8"))["game"] == "tskx"
    parsed = GenerationIndex.from_dict(
        json.loads((library / "tskx" / "index" / "g0007.json").read_text(encoding="utf-8"))
    )
    assert next((item.key, item.files) for item in parsed.entries)[0] == "Assets/Icon/a.png"


def test_publish_seed_keeps_existing_generation(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    seed.publish_seed(library, "tskx", seed_root)

    again = seed.publish_seed(library, "tskx", seed_root)

    assert again.status == "existing"
    assert manifest.read_manifest(library).games[0].generation == "g0007"


def test_publish_seed_upgrades_older_metadata_generation(tmp_path):
    """插件升级带来的新快照代际更大时替换旧快照。"""
    library = tmp_path / "library"
    library.mkdir()
    seed.publish_seed(library, "tskx", _seed_tree(tmp_path / "old", generation="g0007"))

    result = seed.publish_seed(
        library, "tskx", _seed_tree(tmp_path / "new", generation="g0010")
    )

    assert result.status == "published"
    entry = manifest.read_manifest(library).games[0]
    assert (entry.generation, entry.metadata) == ("g0010", True)


def test_publish_seed_keeps_newer_local_metadata_generation(tmp_path):
    """本地快照比自带快照新时保留本地，不因插件降级而回退。"""
    library = tmp_path / "library"
    library.mkdir()
    seed.publish_seed(
        library, "tskx", _seed_tree(tmp_path / "newer", generation="g0010")
    )

    result = seed.publish_seed(
        library, "tskx", _seed_tree(tmp_path / "older", generation="g0007")
    )

    assert result.status == "existing"
    assert manifest.read_manifest(library).games[0].generation == "g0010"


def _commit_real_generation(library: Path, source: str, generation: str) -> None:
    """把一份快照索引改造成真实代际指针，用于验证快照不覆盖已下载资源。"""
    document = json.loads(
        (library / "tskx" / "index" / f"{source}.json").read_text(encoding="utf-8")
    )
    document["generation"] = generation
    path = library / "tskx" / "index" / f"{generation}.json"
    _write_json(path, document)
    index = GenerationIndex.from_dict(document)
    manifest.commit(
        library,
        "tskx",
        generation=generation,
        index_path=f"tskx/index/{generation}.json",
        index=index,
    )


def test_publish_seed_never_replaces_real_generation(tmp_path):
    """真实代际即使比自带快照旧也不被覆盖。"""
    library = tmp_path / "library"
    library.mkdir()
    seed.publish_seed(library, "tskx", _seed_tree(tmp_path / "first", generation="g0005"))
    _commit_real_generation(library, "g0005", "g0006")

    result = seed.publish_seed(
        library, "tskx", _seed_tree(tmp_path / "newer", generation="g0010")
    )

    assert result.status == "existing"
    entry = manifest.read_manifest(library).games[0]
    assert (entry.generation, entry.metadata) == ("g0006", False)


def test_publish_seed_refreshes_metadata_generation_when_seed_changes(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    first = seed.publish_seed(library, "tskx", seed_root)
    assert first.status == "published"
    extra = library / "tskx" / "user-note.txt"
    extra.write_text("keep", encoding="utf-8")

    derived = b'{"schema":1,"game":"tskx","updated":true}'
    (seed_root / "derived" / "book.json").write_bytes(derived)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    for item in descriptor["files"]:
        if item["path"] == "derived/book.json":
            item["bytes"] = len(derived)
            item["sha256"] = _digest(derived)
    descriptor_path.write_bytes(
        json.dumps(descriptor, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )

    again = seed.publish_seed(library, "tskx", seed_root)

    assert again.status == "published"
    assert (library / "tskx" / "derived" / "book.json").read_bytes() == derived
    assert extra.read_text(encoding="utf-8") == "keep"
    assert manifest.read_manifest(library).games[0].metadata is True
    assert seed.publish_seed(library, "tskx", seed_root).status == "existing"


def test_publish_seed_rejects_missing_seeded_file(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    (seed_root / "assets" / "icon" / "ab" / "cd.png").unlink()

    with pytest.raises(seed.SeedError, match=r"字节数不符|不存在"):
        seed.publish_seed(library, "tskx", seed_root)
    assert manifest.read_manifest(library) is None


def test_publish_seed_rejects_index_reference_outside_seed(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    index_path = seed_root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["entries"][0]["files"][0]["path"] = "assets/other/missing.png"
    data = _write_json(index_path, index)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    for row in descriptor["files"]:
        if row["path"] == "index.json":
            row["bytes"] = len(data)
            row["sha256"] = _digest(data)
    _write_json(descriptor_path, descriptor)

    with pytest.raises(seed.SeedError, match="未随包文件"):
        seed.publish_seed(library, "tskx", seed_root)
    assert manifest.read_manifest(library) is None


def test_publish_seed_accepts_story_catalog_file(tmp_path):
    """TSKX 章节标题清单位于 ``story/``，快照必须能发布它。"""
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    catalog = b'{"schema":1,"entries":[]}'
    (seed_root / "story").mkdir()
    (seed_root / "story" / "catalog.json").write_bytes(catalog)
    index_path = seed_root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["entries"].append({
        "key": "story/catalog.json",
        "kind": "story",
        "group": "",
        "tags": [],
        "files": [{
            "path": "story/catalog.json",
            "role": "text",
            "bytes": len(catalog),
            "sha256": _digest(catalog),
        }],
        "source_bundles": [],
        "depends_on": [],
        "complete": True,
        "ext": {},
    })
    data = _write_json(index_path, index)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    descriptor["entry_count"] = 3
    for row in descriptor["files"]:
        if row["path"] == "index.json":
            row["bytes"] = len(data)
            row["sha256"] = _digest(data)
    descriptor["files"].append(
        {"path": "story/catalog.json", "bytes": len(catalog), "sha256": _digest(catalog)}
    )
    _write_json(descriptor_path, descriptor)

    result = seed.publish_seed(library, "tskx", seed_root)

    assert result.status == "published"
    assert (library / "tskx" / "story" / "catalog.json").read_bytes() == catalog


def test_publish_seed_accepts_native_ui_files(tmp_path):
    """播放器读取的原生界面规格与贴图属于快照允许内容。"""
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    document = b'{"schema":1,"nodes":[]}'
    texture = b"native-png"
    (seed_root / "native-ui" / "tskx").mkdir(parents=True)
    (seed_root / "native-ui" / "tskx.json").write_bytes(document)
    (seed_root / "native-ui" / "tskx" / "button.png").write_bytes(texture)
    index_path = seed_root / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["entries"].append({
        "key": "native-ui/tskx.json",
        "kind": "other",
        "group": "native-ui",
        "tags": ["native-ui"],
        "files": [
            {
                "path": "native-ui/tskx.json",
                "role": "text",
                "bytes": len(document),
                "sha256": _digest(document),
            },
            {
                "path": "native-ui/tskx/button.png",
                "role": "texture",
                "bytes": len(texture),
                "sha256": _digest(texture),
            },
        ],
        "source_bundles": [],
        "depends_on": [],
        "complete": True,
        "ext": {},
    })
    data = _write_json(index_path, index)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    descriptor["entry_count"] = 3
    for row in descriptor["files"]:
        if row["path"] == "index.json":
            row["bytes"] = len(data)
            row["sha256"] = _digest(data)
    descriptor["files"].extend([
        {"path": "native-ui/tskx.json", "bytes": len(document), "sha256": _digest(document)},
        {"path": "native-ui/tskx/button.png", "bytes": len(texture), "sha256": _digest(texture)},
    ])
    _write_json(descriptor_path, descriptor)

    result = seed.publish_seed(library, "tskx", seed_root)

    assert result.status == "published"
    assert (library / "tskx" / "native-ui" / "tskx.json").read_bytes() == document
    assert (library / "tskx" / "native-ui" / "tskx" / "button.png").read_bytes() == texture


def _add_catalog(
    seed_root: Path,
    *,
    name: str = "catalog_1.bin",
    payload: bytes = b"catalog-bytes",
) -> str:
    """往最小快照里加一份 gzip catalog，返回快照内相对路径。"""
    compressed = gzip.compress(payload)
    relative = f"catalog/{name}.gz"
    target = seed_root / Path(*relative.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(compressed)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    descriptor["files"].append(
        {"path": relative, "bytes": len(compressed), "sha256": _digest(compressed)}
    )
    descriptor["catalogs"] = [
        {
            "path": relative,
            "name": name,
            "bytes": len(compressed),
            "sha256": _digest(compressed),
            "encoding": "gzip",
        }
    ]
    _write_json(descriptor_path, descriptor)
    return relative


def test_publish_seed_writes_catalogs_into_cache(tmp_path):
    """catalog 不进游戏树，解压到下载缓存根供按需下载绑定目录。"""
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    _add_catalog(seed_root)
    cache_root = tmp_path / "cache"

    result = seed.publish_seed(
        library,
        "tskx",
        seed_root,
        catalog_cache_path=cache_root,
    )

    assert result.status == "published"
    assert result.catalogs == 1
    assert (cache_root / "catalog" / "catalog_1.bin").read_bytes() == b"catalog-bytes"
    assert not (library / "tskx" / "catalog").exists()


def test_publish_seed_publishes_catalogs_for_existing_generation(tmp_path):
    """已有代际时仍补写 catalog，插件升级后旧库也能立即按需下载。"""
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    _add_catalog(seed_root)
    first = seed.publish_seed(library, "tskx", seed_root)

    assert first.status == "published"
    assert first.catalogs == 0
    assert any("catalog 缓存路径" in warning for warning in first.warnings)

    cache_root = tmp_path / "cache"
    again = seed.publish_seed(
        library,
        "tskx",
        seed_root,
        catalog_cache_path=cache_root,
    )

    assert again.status == "existing"
    assert again.catalogs == 1
    assert (cache_root / "catalog" / "catalog_1.bin").read_bytes() == b"catalog-bytes"


def test_publish_seed_keeps_existing_download_index(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    download_index = tmp_path / "download.json"
    download_index.write_text('{"game":"tskx","existing":true}', encoding="utf-8")

    result = seed.publish_seed(
        library, "tskx", seed_root, download_index_path=download_index
    )

    assert result.status == "published"
    assert "existing" in download_index.read_text(encoding="utf-8")
    assert any("保留现有版本" in item for item in result.warnings)


def test_publish_seed_skips_download_index_with_other_catalog_hash(tmp_path):
    """清单身份与快照不一致时不把坏清单写进缓存，留下警告。"""
    library = tmp_path / "library"
    library.mkdir()
    seed_root = _seed_tree(tmp_path)
    descriptor_path = seed_root / "seed.json"
    descriptor = json.loads(descriptor_path.read_text(encoding="utf-8"))
    mismatched = json.dumps(
        {
            "schema": 1,
            "game": "tskx",
            "source_asset_version": "v1",
            "catalog_hash": "other-hash",
            "entries": [],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    compressed = gzip.compress(mismatched)
    (seed_root / "download" / "index.json.gz").write_bytes(compressed)
    descriptor["download"]["bytes"] = len(compressed)
    descriptor["download"]["sha256"] = _digest(compressed)
    _write_json(descriptor_path, descriptor)
    download_index = tmp_path / "download.json"

    result = seed.publish_seed(
        library, "tskx", seed_root, download_index_path=download_index
    )

    assert result.status == "published"
    assert any("catalog 哈希" in item for item in result.warnings)
    assert not download_index.exists()
