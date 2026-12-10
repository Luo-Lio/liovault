# tests/core/test_paths.py
import pytest

from core.library.paths import UnsafePath, asset_relpath, is_reserved_name, normalize_relative, sha8


@pytest.mark.parametrize("bad", [
    "", "/etc/passwd", "C:\\Windows\\x", "c:/x", "\\\\host\\share\\x",
    "../x", "a/../../x", "a/./../x", "..", "x/..",
    "con", "CON", "a/CON", "a/NUL.txt", "a/COM1", "a/LPT9.log", "x/com1",
    "a/b.", "a/b ", "a/b  ", "a/file:stream",
    "a/b<c", "a/b>c", "a/b\"c", "a/b|c", "a/b?c", "a/b*c",
    "a/\x00b", "a/\x01b", "a/\x1fb", "a/\x7fb",        # U+0000-001F 与控制字符
])
def test_normalize_relative_rejects(bad):
    with pytest.raises(UnsafePath):
        normalize_relative(bad)

@pytest.mark.parametrize("ok,expect", [
    ("a/b/c.png", "a/b/c.png"), ("a\\b\\c.png", "a/b/c.png"),
    ("x/COM1x.log", "x/COM1x.log"), ("a/  b", "a/  b"), ("a/COM10", "a/COM10"),
])
def test_normalize_relative_accepts(ok, expect):
    assert normalize_relative(ok) == expect

def test_reserved_name_variants():
    for n in ["con", "CON", "CON.txt", "nul.log", "com1", "lpt9"]:
        assert is_reserved_name(n), n
    for n in ["con1", "COM10", "console", "x"]:
        assert not is_reserved_name(n), n

def test_sha8_validates_hex_length():
    assert sha8("a" * 64) == "a" * 8
    for bad in ["", "abc", "A" * 64, "g" * 64, "a" * 63, "a" * 65]:
        with pytest.raises(UnsafePath):
            sha8(bad)

def test_asset_relpath_guards():
    d = "a" * 64
    assert asset_relpath("bg", d, "bg_adv_001_1.png") == "assets/bg/aaaaaaaa/bg_adv_001_1.png"
    for bad_name in ["../evil.png", "sub/x.png", ""]:
        with pytest.raises(UnsafePath):
            asset_relpath("bg", d, bad_name)
    with pytest.raises(UnsafePath):
        asset_relpath("weirdkind", d, "x.png")
