# core/catalog/addressables.py
"""Addressables 清单解析(自 ``tools/build_index.py`` 迁移,不原地改写源脚本)。

口径来源(行号对 ``tools/build_index.py`` 的 2026-10-15 版):
* ``:178-191`` ``parse_buckets`` —— bucket 区布局;
* ``:194-218`` ``build_key_table`` —— **只按 bucket 的 keyId 字节偏移**重建全量键表;
* ``:221-288`` ``Catalog`` —— provider **按名字查**(主清单与声音清单的 provider 顺序相反),
  ``entry()`` 取 ``4 + 28*idx`` 处的 7 个 int32,``key_to_bundle()`` 的裸键回落路径。

本模块把上述口径固化为可测代码;源脚本保留原样,便于逐行对照。
"""

from __future__ import annotations

import base64
import collections
import json
import struct


def parse_buckets(buf: bytes) -> dict[int, list[int]]:
    """解析 bucket 区。

    布局:``[int32 count]`` 后每桶 ``[int32 keyId][int32 cnt][int32 entryId*cnt]``
    (``tools/build_index.py:183-190``)。

    Args:
        buf: ``m_BucketDataString`` base64 解码后的原始字节。

    Returns:
        dict[int, list[int]]: ``{keyId(键区字节偏移): [entryId, ...]}``;
        同一 keyId 出现于多个桶时按出现序拼接。

    Complexity:
        时间 O(桶数 + 条目总数),空间 O(条目总数)。
    """
    n = struct.unpack_from("<i", buf, 0)[0]
    o = 4
    buckets: dict[int, list[int]] = {}
    for _ in range(n):
        key_id, cnt = struct.unpack_from("<ii", buf, o)
        o += 8
        eids = struct.unpack_from(f"<{cnt}i", buf, o)
        o += 4 * cnt
        buckets.setdefault(key_id, []).extend(eids)
    return buckets


def build_key_table(key_data: bytes, offsets: list[int]) -> list[tuple[int, str, object]]:
    """按 bucket 的 keyId(字节偏移)重建全量键表。

    为什么不能靠猜长度遍历:键表里混着**裸 int 键**,猜长度的写法会在裸键区
    提前停下,漏掉它们并让后面全体序号错位 —— 这就是旧口径少读 12 万键的原因
    (``tools/build_index.py:196-200``)。

    Args:
        key_data: ``m_KeyDataString`` base64 解码后的原始字节。
        offsets: 键在 ``key_data`` 中的字节偏移(即 bucket 的 keyId)。

    Returns:
        list[tuple[int, str, object]]: 每项 ``(offset, kind, value)``;
        ``kind`` 为 ``"str"`` / ``"int"``;越界偏移为 ``"bad"`` 且 ``value`` 为 ``None``。

    Complexity:
        时间 O(键数 × 单键长度),空间 O(键数)。
    """
    keys: list[tuple[int, str, object]] = []
    for o in offsets:
        if o < 0 or o >= len(key_data):
            keys.append((o, "bad", None))
            continue
        tag = key_data[o]
        if tag in (0, 1):
            ln = struct.unpack_from("<i", key_data, o + 1)[0]
            payload = key_data[o + 5:o + 5 + ln]
            try:
                text = payload.decode("utf-8" if tag == 0 else "utf-16-le")
            except UnicodeDecodeError:
                text = payload.decode("utf-8", errors="replace")
            keys.append((o, "str", text))
        else:
            keys.append((o, "int", struct.unpack_from("<i", key_data, o)[0]))
    return keys


class Catalog:
    """一个已解析的 Addressables 清单(``tools/build_index.py:221-288``)。

    Args:
        raw_json: 清单 JSON 的原始字节(UTF-8)。
        label: 清单标识(``"main"`` / ``"sound"``),只作标记,不参与解析。

    Attributes:
        label: 清单标识。
        providers: provider 全名去掉命名空间后的短名列表。
        internal_ids: ``m_InternalIds``(保留供后续使用,本类不消费)。
        prefixes: ``m_InternalIdPrefixes``(保留供后续使用,本类不消费)。
        buckets: ``{keyId(键区字节偏移): [entryId, ...]}``。
        keys: 全量键表 ``[(offset, kind, value), ...]``,按偏移升序。
        entry_data: 条目区原始字节。
        entry_count: 条目数。
        asset_provider: ``BundledAssetProvider`` 的下标(缺名时回落 1)。
        bundle_provider: ``AssetBundleProvider`` 的下标(缺名时回落 0)。
    """

    def __init__(self, raw_json: bytes, label: str) -> None:
        """解析清单 JSON 并建立键表 / 桶 / provider 下标。

        Args:
            raw_json: 清单 JSON 的原始字节(UTF-8)。
            label: 清单标识。

        Raises:
            json.JSONDecodeError: ``raw_json`` 不是合法 JSON。
            KeyError: 缺少 ``m_KeyDataString`` / ``m_BucketDataString`` / ``m_EntryDataString``。
        """
        data = json.loads(raw_json.decode("utf-8"))
        self.label = label
        self.providers = [p.rsplit(".", 1)[-1] for p in data.get("m_ProviderIds", [])]
        self.internal_ids = data.get("m_InternalIds", [])
        self.prefixes = data.get("m_InternalIdPrefixes", [])
        tabs = {k: base64.b64decode(data[k])
                for k in ("m_KeyDataString", "m_BucketDataString", "m_EntryDataString")}
        self.buckets = parse_buckets(tabs["m_BucketDataString"])
        self.keys = build_key_table(tabs["m_KeyDataString"], sorted(self.buckets))
        self.entry_data = tabs["m_EntryDataString"]
        self.entry_count = struct.unpack_from("<i", self.entry_data, 0)[0]
        # provider 下标**按名字查** —— 主清单与声音清单的顺序是相反的。
        self.asset_provider = (self.providers.index("BundledAssetProvider")
                               if "BundledAssetProvider" in self.providers else 1)
        self.bundle_provider = (self.providers.index("AssetBundleProvider")
                                if "AssetBundleProvider" in self.providers else 0)

    def entry(self, idx: int) -> tuple[int, ...]:
        """取第 idx 条条目的 7 个 int32。

        Args:
            idx: 条目下标(0 起)。

        Returns:
            tuple[int, ...]: ``(internalId, providerId, dependencyKey, depHash,
            dataIndex, primaryKey, resourceType)`` 共 7 列。

        Complexity:
            时间 O(1),空间 O(1)。
        """
        return struct.unpack_from("<7i", self.entry_data, 4 + 28 * idx)

    def bundle_of_ordinal(self, ordinal: int) -> str | None:
        """把「全量键序号」解析成 bundle 名(裸 int 键走 bucket 回落)。

        Args:
            ordinal: 全量键序号(``self.keys`` 的下标)。

        Returns:
            str | None: bundle 名;序号越界或无法解析时为 None。
        """
        if not 0 <= ordinal < len(self.keys):
            return None
        off, kind, val = self.keys[ordinal]
        if kind == "str" and isinstance(val, str) and val.endswith(".bundle"):
            return val
        for e in self.buckets.get(off, ()):
            c = self.entry(e)
            if (c[1] == self.bundle_provider and 0 <= c[5] < len(self.keys)
                    and self.keys[c[5]][1] == "str"):
                candidate = self.keys[c[5]][2]
                if isinstance(candidate, str):
                    return candidate
        return None

    def key_to_bundle(self) -> dict[str, str]:
        """键 -> ``'<32hex>.bundle'``。

        规则(``tools/build_index.py:246-288``):取该键条目的 col2(**全量键序号**):
          · 该键是 ``.bundle`` 字符串 -> 就是它;
          · 该键是裸 int 键 -> 落到该键自己的 bucket,找 ``bundle_provider``
            条目,取其 primaryKey(col5)。

        Returns:
            dict[str, str]: 可解析为 bundle 的字符串键 -> bundle 名;
            裸 int 键与解不出的键不出现在结果里。

        Complexity:
            时间 O(条目数 + 桶内条目数),空间 O(键数)。
        """
        key_ord = {off: val for off, _, val in self.keys}
        # 保留自源实现:该索引在现行 key_to_bundle 判定中未被使用,
        # 保留以免与 tools/build_index.py 的逐行对照出现漂移。
        pk_to_entries = collections.defaultdict(list)
        for e in range(self.entry_count):
            c = self.entry(e)
            if (c[1] == self.asset_provider and 0 <= c[5] < len(self.keys)
                    and self.keys[c[5]][1] == "str"):
                pk_to_entries[c[5]].append(e)

        out = {}
        for key_id, entry_ids in self.buckets.items():
            key = key_ord.get(key_id)
            if not isinstance(key, str):
                continue
            for e in entry_ids:
                c = self.entry(e)
                if c[1] != self.asset_provider:
                    continue
                bundle = self.bundle_of_ordinal(c[2])
                if bundle:
                    out[key] = bundle
                    break
        return out
