"""插件目录快照打包工具：索引裁剪、文件登记与描述文件。"""

from __future__ import annotations

import gzip
import hashlib
import json

import pytest

from core.library import manifest, seed
from tools import seed_pack


def _index_document(*, generation: str = "g0007") -> dict:
    return {
        "schema": 1,
        "game": "tskx",
        "generation": generation,
        "source": {"asset_version": "v1", "catalog_hash": "hash"},
        "entries": [
            {
                "key": "Assets/Icon/chara_1_2_1.png",
                "kind": "icon",
                "group": "1",
                "tags": [],
                "files": [
                    {
                        "path": "assets/icon/abcd1234/chara_1_2_1.png",
                        "role": "texture",
                        "bytes": 4,
                        "sha256": "a" * 64,
                    }
                ],
                "source_bundles": [],
                "depends_on": [],
                "complete": True,
                "ext": {},
            },
            {
                "key": "Assets/Story/a.chapter.asset",
                "kind": "story",
                "group": "a",
                "tags": [],
                "files": [{"path": "assets/text/a.json", "role": "text", "bytes": 1, "sha256": "b" * 64}],
                "source_bundles": [{"name": "a.bundle", "sha256": "c" * 64}],
                "depends_on": [],
                "complete": True,
                "ext": {},
            },
        ],
    }


def test_strip_index_keeps_entries_and_only_selected_files():
    stripped = seed_pack.strip_index(
        _index_document(), ["assets/icon/abcd1234/chara_1_2_1.png"]
    )

    assert len(stripped["entries"]) == 2
    icon, story = stripped["entries"]
    assert [item["path"] for item in icon["files"]] == [
        "assets/icon/abcd1234/chara_1_2_1.png"
    ]
    assert icon["complete"] is True
    assert story["files"] == []
    # 没有文件就不能再声明完整。
    assert story["complete"] is False


def test_strip_index_requires_identity_fields():
    document = _index_document()
    document.pop("source")

    with pytest.raises(seed_pack.SeedPackError, match="source"):
        seed_pack.strip_index(document, [])


def test_seed_writer_builds_publishable_descriptor(tmp_path):
    root = tmp_path / "seed"
    writer = seed_pack.SeedWriter(
        root,
        game="tskx",
        generation="g0007",
        source={"asset_version": "v1", "catalog_hash": "hash"},
    )
    icon_file = tmp_path / "chara.png"
    icon_file.write_bytes(b"png!")
    derived = b'{"schema":1}'
    download = b'{"schema":1,"game":"tskx","entries":[]}'

    document = writer.build(lambda target: (
        target.set_index(seed_pack.strip_index(
            _index_document(), ["assets/icon/abcd1234/chara_1_2_1.png"]
        )),
        target.add_path("assets/icon/abcd1234/chara_1_2_1.png", icon_file),
        target.add_bytes("derived/book.json", derived),
        target.set_download(download),
        target.add_catalog("catalog_1.bin", b"catalog-bytes"),
    ))

    assert document["schema"] == seed_pack.SEED_SCHEMA
    assert document["game"] == "tskx"
    assert document["generation"] == "g0007"
    assert document["entry_count"] == 2
    paths = {row["path"]: row for row in document["files"]}
    assert set(paths) == {
        "index.json",
        "derived/book.json",
        "assets/icon/abcd1234/chara_1_2_1.png",
        "catalog/catalog_1.bin.gz",
    }
    catalog = document["catalogs"][0]
    assert catalog["name"] == "catalog_1.bin"
    assert catalog["path"] == "catalog/catalog_1.bin.gz"
    assert catalog["encoding"] == "gzip"
    assert gzip.decompress((root / catalog["path"]).read_bytes()) == b"catalog-bytes"
    assert catalog["path"] in paths
    assert paths["assets/icon/abcd1234/chara_1_2_1.png"] == {
        "path": "assets/icon/abcd1234/chara_1_2_1.png",
        "bytes": 4,
        "sha256": hashlib.sha256(b"png!").hexdigest(),
    }
    assert document["download"]["encoding"] == "gzip"
    assert gzip.decompress(
        (root / document["download"]["path"]).read_bytes()
    ) == download
    assert json.loads((root / "seed.json").read_text(encoding="utf-8")) == document


def test_seed_writer_output_publishes_into_library(tmp_path):
    root = tmp_path / "seed"
    writer = seed_pack.SeedWriter(
        root,
        game="tskx",
        generation="g0007",
        source={"asset_version": "v1", "catalog_hash": "hash"},
    )
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"png!")

    def populate(target):
        target.set_index(
            seed_pack.strip_index(
                _index_document(), ["assets/icon/abcd1234/chara_1_2_1.png"]
            )
        )
        target.add_path("assets/icon/abcd1234/chara_1_2_1.png", icon)
        target.add_bytes("derived/book.json", b'{"schema":1}')

    writer.build(populate)
    library = tmp_path / "library"
    library.mkdir()
    result = seed.publish_seed(library, "tskx", root)

    assert result.status == "published"
    assert result.entries == 2
    pointer = manifest.read_manifest(library).games[0]
    assert (pointer.generation, pointer.entry_count) == ("g0007", 2)
    assert pointer.metadata is True
    assert pointer.complete is False
    assert (library / "tskx" / "derived" / "book.json").is_file()


def test_seed_writer_rejects_path_outside_allowed_prefixes(tmp_path):
    writer = seed_pack.SeedWriter(
        tmp_path / "seed",
        game="tskx",
        generation="g0007",
        source={"asset_version": "v1", "catalog_hash": "hash"},
    )

    with pytest.raises(seed_pack.SeedPackError, match="前缀"):
        writer.build(lambda target: target.add_bytes("other/a.json", b"{}"))
