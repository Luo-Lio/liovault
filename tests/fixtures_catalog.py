# tests/fixtures_catalog.py
"""合成 Addressables 清单的构造助手(仅供测试)。

与 :mod:`core.catalog.addressables` 共用同一套字节口径,口径来源是
``tools/build_index.py``(该脚本**不被本模块改动**,只作参照):

* ``tools/build_index.py:230-231`` —— ``m_KeyDataString`` / ``m_BucketDataString`` /
  ``m_EntryDataString`` 三个字段都是 **base64 字符串**,``base64.b64decode`` 后即为原始字节;
* ``tools/build_index.py:183-190`` —— bucket 区 ``[int32 count]`` +
  每桶 ``[int32 keyId][int32 cnt][int32 entryId*cnt]``;
* ``tools/build_index.py:208-217`` —— 键区:首字节 tag ``0``(utf-8)/``1``(utf-16-le) +
  ``int32 长度`` + 载荷;tag 非 0/1 时按**裸 int32** 读取;
* ``tools/build_index.py:234-235`` 与 ``:244`` —— 条目区 ``[int32 count]`` +
  每条 7 个 int32(第 idx 条起始于 ``4 + 28*idx``)。

本模块只做「反向组装」:给定键 / 桶 / 条目 / provider,产出能被 ``Catalog`` 真实解析
的清单 JSON 字节。**不要**用假对象绕过解析 —— 测试正是靠真实解析来验证口径。
"""

from __future__ import annotations

import base64
import json
import struct

# 键区 tag 字节:与 tools/build_index.py:208 的判定 (0, 1) 对应。
TAG_UTF8 = 0
TAG_UTF16 = 1

# 每条条目的 int32 个数(与 tools/build_index.py:244 的 "<7i" 对应)。
ENTRY_INT32_COUNT = 7


def key_str(s: str) -> bytes:
    """把一个字符串键编码成键区字节。

    布局:``tag(0) + int32 长度 + utf-8 载荷``,与
    ``tools/build_index.py:208-215`` 的读取口径一致。

    Args:
        s: 键文本。

    Returns:
        bytes: 该键在 ``m_KeyDataString`` 中占用的字节。
    """
    payload = s.encode("utf-8")
    return bytes([TAG_UTF8]) + struct.pack("<i", len(payload)) + payload


def key_int(n: int) -> bytes:
    """把一个裸 int 键编码成键区字节。

    布局:小端 int32(无 tag 前缀)—— 首字节非 0/1 时,
    ``tools/build_index.py:216-217`` 会把它读成裸 int。

    Args:
        n: 键值。

    Returns:
        bytes: 4 字节小端 int32。

    Note:
        首字节为 ``0`` / ``1`` 的整数会被同一解析口径误判为字符串 tag;
        构造用例时避开这两个值(迁移口径如此,本助手不改写它)。
    """
    return struct.pack("<i", n)


def _key_bytes(kind: str, value: object) -> bytes:
    """把 ``(kind, value)`` 形式的键编码成键区字节。

    Args:
        kind: ``"str"`` 或 ``"int"``。
        value: ``kind="str"`` 时为文本,``kind="int"`` 时为整数。

    Returns:
        bytes: 该键在 ``m_KeyDataString`` 中占用的字节。

    Raises:
        ValueError: ``kind`` 不是 ``"str"`` / ``"int"``。
    """
    if kind == "str":
        return key_str(str(value))
    if kind == "int":
        return key_int(int(value))  # type: ignore[arg-type]
    raise ValueError(f"未知键类型:{kind!r}(只支持 'str' / 'int')")


def _pack_buckets(buckets: dict[int, list[int]]) -> bytes:
    """把 ``{keyId: [entryId, ...]}`` 打包成 bucket 区字节。

    布局与 ``tools/build_index.py:183-190`` 的 ``parse_buckets`` 互为逆操作:
    ``[int32 桶数]`` + 每桶 ``[int32 keyId][int32 entry 数][int32 entryId * n]``。

    Args:
        buckets: 键区字节偏移 -> 该桶内的条目下标列表(按插入序写盘)。

    Returns:
        bytes: ``m_BucketDataString`` 解码后的原始字节。
    """
    out = bytearray(struct.pack("<i", len(buckets)))
    for key_id, entry_ids in buckets.items():
        out += struct.pack("<ii", key_id, len(entry_ids))
        for eid in entry_ids:
            out += struct.pack("<i", eid)
    return bytes(out)


def _pack_entries(entries: list[tuple[int, ...]]) -> bytes:
    """把条目列表打包成条目区字节。

    布局与 ``tools/build_index.py:234-235``、``:244`` 互为逆操作:
    ``[int32 条目数]`` + 每条 ``7 个 int32``。

    Args:
        entries: 每条为 7 个 int32 的元组。

    Returns:
        bytes: ``m_EntryDataString`` 解码后的原始字节。

    Raises:
        struct.error: 某条目的 int32 个数不是 7。
    """
    out = bytearray(struct.pack("<i", len(entries)))
    for entry in entries:
        out += struct.pack(f"<{ENTRY_INT32_COUNT}i", *entry)
    return bytes(out)


def _b64(raw: bytes) -> str:
    """标准 base64 编码(与 ``Catalog`` 的 ``base64.b64decode`` 对称)。

    Args:
        raw: 原始字节。

    Returns:
        str: ASCII base64 文本。
    """
    return base64.b64encode(raw).decode("ascii")


def synthetic_catalog(
    keys: list[tuple[str, object]],
    buckets: dict[int, list[int]],
    entries: list[tuple[int, ...]],
    providers: list[str],
    key_blob: bytes | None = None,
) -> bytes:
    """反向组装一份可被 :class:`~core.catalog.addressables.Catalog` 解析的清单 JSON。

    Args:
        keys: 键表 ``[(kind, value), ...]``,``kind`` 为 ``"str"`` / ``"int"``;
            **仅在 ``key_blob`` 为 None 时**用于拼接键区字节。
        buckets: ``{keyId(键区字节偏移): [entryId, ...]}``。
        entries: 条目列表,每条 7 个 int32(``Catalog.entry`` 的列口径)。
        providers: ``m_ProviderIds`` 内容(全名或短名均可,``Catalog`` 只取末段)。
        key_blob: 给定则直接作为键区字节(供手写偏移 / 裸键的用例)。

    Returns:
        bytes: UTF-8 编码的清单 JSON 字节。

    Raises:
        ValueError: ``keys`` 中出现 ``"str"`` / ``"int"`` 之外的 kind。
        struct.error: 某条目的 int32 个数不是 7。
    """
    if key_blob is None:
        key_blob = b"".join(_key_bytes(kind, value) for kind, value in keys)
    doc = {
        "m_ProviderIds": list(providers),
        "m_InternalIds": [],
        "m_InternalIdPrefixes": [],
        "m_KeyDataString": _b64(key_blob),
        "m_BucketDataString": _b64(_pack_buckets(buckets)),
        "m_EntryDataString": _b64(_pack_entries(entries)),
    }
    return json.dumps(doc).encode("utf-8")
