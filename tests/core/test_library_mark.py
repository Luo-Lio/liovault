"""库标记 ``library.json`` 用例。

覆盖:首次补写、幂等不重写、缺目录自建、损坏/结构不对显式报错、schema 不兼容
报 :class:`IncompatibleLibrary`、旧库(只有 manifest)首次打开自动补写。
"""

import json

import pytest

from core.library.library_json import (
    LIBRARY_NAME,
    LibraryMarkError,
    ensure_library,
    read_library,
)
from core.library.schema import IncompatibleLibrary


def test_ensure_creates_mark_with_schema_and_id(tmp_path):
    """首次打开:补写 ``library.json``,ID 是 32 位 hex。"""
    mark = ensure_library(tmp_path)
    assert mark.schema == 1
    assert len(mark.library_id) == 32 and mark.library_id == mark.library_id.lower()
    doc = json.loads((tmp_path / LIBRARY_NAME).read_text(encoding="utf-8"))
    assert doc == {"schema": 1, "library_id": mark.library_id}


def test_ensure_is_idempotent_and_never_rewrites(tmp_path):
    """再次打开返回同一标记,且不重写文件(字节不变)。"""
    first = ensure_library(tmp_path)
    before = (tmp_path / LIBRARY_NAME).read_bytes()
    second = ensure_library(tmp_path)
    assert second == first
    assert (tmp_path / LIBRARY_NAME).read_bytes() == before


def test_ensure_creates_missing_root(tmp_path):
    """指向不存在的目录也能建库(空库是正常状态)。"""
    root = tmp_path / "new-root"
    mark = ensure_library(root)
    assert (root / LIBRARY_NAME).is_file() and mark.library_id


def test_corrupt_json_raises_not_overwritten(tmp_path):
    """损坏的标记显式报错,绝不静默覆盖。"""
    (tmp_path / LIBRARY_NAME).write_text("{broken", encoding="utf-8")
    with pytest.raises(LibraryMarkError):
        read_library(tmp_path)
    assert (tmp_path / LIBRARY_NAME).read_text(encoding="utf-8") == "{broken"
    with pytest.raises(LibraryMarkError):
        ensure_library(tmp_path)


def test_bad_structure_raises(tmp_path):
    """非对象或缺 ID 的标记都报错。"""
    (tmp_path / LIBRARY_NAME).write_text('["nope"]', encoding="utf-8")
    with pytest.raises(LibraryMarkError):
        read_library(tmp_path)
    (tmp_path / LIBRARY_NAME).write_text('{"schema": 1}', encoding="utf-8")
    with pytest.raises(LibraryMarkError):
        read_library(tmp_path)


def test_schema_mismatch_raises_incompatible(tmp_path):
    """不认识的 schema 是库不兼容,不是坏文件。"""
    (tmp_path / LIBRARY_NAME).write_text('{"schema": 99, "library_id": "x"}', encoding="utf-8")
    with pytest.raises(IncompatibleLibrary):
        read_library(tmp_path)


def test_legacy_library_without_mark_is_backfilled(tmp_path):
    """旧库(已有 manifest、没有标记)首次打开自动补写,不动既有文件。"""
    (tmp_path / "manifest.json").write_text('{"schema": 1, "games": []}', encoding="utf-8")
    manifest_before = (tmp_path / "manifest.json").read_bytes()
    mark = ensure_library(tmp_path)
    assert mark.library_id
    assert (tmp_path / "manifest.json").read_bytes() == manifest_before
