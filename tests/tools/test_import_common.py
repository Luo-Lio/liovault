"""导入共用合并规则的回归测试。"""

from __future__ import annotations

from core.library import schema
from tools.import_common import merge_entries


def _file(name: str) -> schema.LibraryFile:
    """构造一个可播放的库文件记录。"""
    return schema.LibraryFile(f"assets/{name}", "audio", 4, "a" * 64)


def _entry(key: str, files: list[schema.LibraryFile]) -> schema.IndexEntry:
    """构造一条带文件(或空文件)的索引条目。"""
    return schema.IndexEntry(key, "bgm", "group", [], files, [], [], bool(files), {}, [])


def _index(entries: list[schema.IndexEntry]) -> schema.GenerationIndex:
    """构造最小本地代际索引。"""
    return schema.GenerationIndex(
        1, "demo", "g0001", schema.SourceRef("v1", "h" * 64), entries
    )


def test_merge_entries_keeps_local_files_when_import_entry_has_none():
    """包内空条目不能把本地可播放的 BGM 降级成空条目。"""
    local = _index([_entry("Assets/bgm.ogg", [_file("bgm.ogg")])])

    merged = merge_entries(local, [_entry("Assets/bgm.ogg", [])])

    assert [item.path for item in merged[0].files] == ["assets/bgm.ogg"]
    assert merged[0].complete is True


def test_merge_entries_imported_files_replace_local():
    """包内带文件的条目仍按 key 覆盖本地。"""
    local = _index([_entry("Assets/bgm.ogg", [_file("old.ogg")])])

    merged = merge_entries(local, [_entry("Assets/bgm.ogg", [_file("new.ogg")])])

    assert [item.path for item in merged[0].files] == ["assets/new.ogg"]
