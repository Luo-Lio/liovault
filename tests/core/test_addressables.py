# tests/core/test_addressables.py
import struct

from core.catalog.addressables import Catalog, build_key_table, parse_buckets
from tests.fixtures_catalog import key_int, key_str, synthetic_catalog


def test_parse_buckets():
    buf = struct.pack("<i", 1) + struct.pack("<ii", 0, 1) + struct.pack("<i", 0)
    assert parse_buckets(buf) == {0: [0]}

def test_build_key_table_strings_and_bare_ints():
    blob = key_str("a.bundle") + key_int(7)
    table = build_key_table(blob, [0, len(key_str("a.bundle"))])
    assert table[0][1] == "str" and table[0][2] == "a.bundle"
    assert table[1][1] == "int" and table[1][2] == 7

def test_resource_key_maps_to_its_bundle():
    off_res = len(key_str("a.bundle"))
    raw = synthetic_catalog(
        keys=[("str", "a.bundle"), ("str", "res")],
        buckets={0: [0], off_res: [1]},
        entries=[(0, 0, 0, 0, 0, 0, 0), (0, 1, 0, 0, 0, 1, 0)],
        providers=["AssetBundleProvider", "BundledAssetProvider"])
    cat = Catalog(raw, "main")
    assert (cat.asset_provider, cat.bundle_provider) == (1, 0)
    assert cat.key_to_bundle() == {"res": "a.bundle"}

def test_provider_order_is_looked_up_by_name():
    off_res = len(key_str("a.bundle"))
    raw = synthetic_catalog(
        keys=[("str", "a.bundle"), ("str", "res")],
        buckets={0: [0], off_res: [1]},
        entries=[(0, 1, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 1, 0)],
        providers=["BundledAssetProvider", "AssetBundleProvider"])
    cat = Catalog(raw, "sound")
    assert (cat.asset_provider, cat.bundle_provider) == (0, 1)
    assert cat.key_to_bundle() == {"res": "a.bundle"}

def test_resource_key_resolves_through_bare_int_bundle_key():
    # 键序:0="a.bundle"(str) 1=裸 int 7 2="res"(str)
    # 条目:0=bundle 自身;1=资源条目(col2=1 -> 裸键序号);2=裸键桶内 bundle_provider 条目(col5=0)
    blob = key_str("a.bundle") + key_int(7) + key_str("res")
    off_int = len(key_str("a.bundle"))
    off_res = off_int + len(key_int(7))
    raw = synthetic_catalog(
        keys=[("str", "a.bundle"), ("int", 7), ("str", "res")],
        buckets={0: [0], off_int: [1, 2], off_res: [1]},
        entries=[(0, 0, 0, 0, 0, 0, 0),
                 (0, 1, 1, 0, 0, 2, 0),      # col2=1 -> 裸键序号;col5=2 -> "res"
                 (0, 0, 0, 0, 0, 0, 0)],     # 裸键桶内 bundle_provider,col5=0 -> "a.bundle"
        providers=["AssetBundleProvider", "BundledAssetProvider"],
        key_blob=blob)
    assert Catalog(raw, "main").key_to_bundle() == {"res": "a.bundle"}

def test_empty_catalog_is_valid():
    raw = synthetic_catalog(keys=[], buckets={}, entries=[], providers=["AssetBundleProvider"])
    assert Catalog(raw, "main").entry_count == 0

def test_bundle_of_ordinal_is_public_and_handles_both_forms_and_out_of_range():
    off = len(key_str("a.bundle"))
    cat = Catalog(synthetic_catalog(keys=[("str", "a.bundle"), ("str", "res")],
                                    buckets={0: [0], off: [1]},
                                    entries=[(0, 0, 0, 0, 0, 0, 0), (0, 1, 0, 0, 0, 1, 0)],
                                    providers=["AssetBundleProvider", "BundledAssetProvider"]), "main")
    assert cat.bundle_of_ordinal(0) == "a.bundle"      # 直接就是 .bundle 字符串键
    assert cat.bundle_of_ordinal(99999) is None        # 越界 -> None,不抛异常
