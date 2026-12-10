"""观看层分片:把代际索引按 ``kind`` 拆成小文档。

**解决什么问题**:代际里的 ``index.json`` 是采集侧的完整账本 —— 星骑士主力代际
有十几万条、上百 MB,而观看层一个 ``sha256``、一条 ``source_bundles`` 都不读。
播放页首屏原本要先解析整份账本,低配机上十几秒。

这里按 ``kind`` 拆成 ``<kind>.json``,再加一份 ``index.json`` 当分片清单,全部
写在代际内 ``view/`` 下,随代际一起发布 —— 代际不可变,分片也就天然不可变,可以
长期缓存;不像 ``derived/`` 那样需要额外维护"这份派生还是不是当前代的"。

``voice`` 是例外:它的条目数与体积都占分片总量的大头,而播放一章只需要该章
引用到的几十个音轨。语音按文件名前缀(``a014_002_0001`` 的
``a014``)再拆成 ``voice-<prefix>.json``,清单里用 ``selector`` 标出前缀;播放页
拿到剧本后再按需取对应的几片。旧库仍是整片 ``voice.json``(声明里没有
``selector``),读取端继续兼容。

条目只保留观看层真正读的字段(``key`` / ``kind`` / ``group`` / ``tags`` /
``files[].role`` / ``files[].path``)。**故意不带** ``source_bundles`` /
``depends_on`` / ``complete`` / ``files[].bytes`` / ``files[].sha256``:它们服务
核对与重采,服务端和界面都不消费;带上就把 15 MB 又吹回 101 MB。

旧代际没有 ``view/``(例如早期采集的),观看层按清单里的 ``index`` 字段
退回完整索引 —— 见 :func:`host.view.view_manifest`。

本模块不 import 任何第三方库,也不碰 I/O 之外的采集逻辑,便于离线测试。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from core.library import schema

#: 分片目录名(相对代际根):``generations/<game>/<gen>/view/``。
VIEW_DIR = "view"

#: 分片清单文件名(在 :data:`VIEW_DIR` 内)。
MANIFEST_NAME = "index.json"

#: 分片文档格式版本。
SCHEMA = 1

#: 无法归类时的兜底 ``kind``。
FALLBACK_KIND = "other"

#: 需要再按音轨前缀拆片的类别。
VOICE_KIND = "voice"

#: 语音少于这个条数时不拆:小分片拆开只会增加请求数与清单体积。
VOICE_SPLIT_MIN_ENTRIES = 100

#: 平均每个前缀至少这么多条才拆,避免「一条一个前缀」的库被拆成上千片。
VOICE_SPLIT_MIN_PER_SELECTOR = 10

#: 音轨前缀:文件名第一段(``vo_`` 取前两段),只允许字母数字与连字符。
_VOICE_SELECTOR = re.compile(r"[A-Za-z0-9-]{1,64}\Z")

#: 前缀不合法时的兜底 selector(与正常前缀保持同一字符集)。
VOICE_FALLBACK_SELECTOR = "misc"

#: 语音子分片文件名:``voice-<selector>.json``。
VOICE_FILE = re.compile(r"voice-([A-Za-z0-9-]{1,64})\.json\Z")


class ViewIndexError(ValueError):
    """分片内容不可用(条目结构不符、文件路径不安全)。"""


def safe_kind(kind: Any) -> str:
    """把条目的 ``kind`` 收窄成可安全用作分片文件名的值。

    ``kind`` 会拼进 ``<kind>.json``,所以只接受 :data:`core.library.schema.KINDS`
    里的值;旧代际遗留的未知类别一律归入 ``other``,既不丢条目,也不会让文件名
    跑出预期集合。

    Args:
        kind: 索引条目里的 ``kind``。

    Returns:
        str: 合法 ``kind``;不认识或为空时返回 ``"other"``。

    复杂度:
        时间/空间 O(1)。
    """
    return kind if isinstance(kind, str) and kind in schema.KINDS else FALLBACK_KIND


def voice_selector(key: Any) -> str:
    """取音轨 key 的分片前缀。

    Args:
        key: 索引条目的 key,形如
            ``Assets/AssetBundles/Sound/Voice/MainScenario/MainScenario0001/a014_002_0001.ogg``。

    Returns:
        str: 文件名第一段;``vo_<单位>_<编号>`` 取 ``vo-<单位>``;不合法或为空时
        返回 :data:`VOICE_FALLBACK_SELECTOR`。前端必须用同一规则推算,否则会漏取。

    复杂度:
        时间/空间 O(key 长度)。
    """
    if not isinstance(key, str):
        return VOICE_FALLBACK_SELECTOR
    name = key.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    parts = name.split("_")
    prefix = parts[0]
    # 图鉴语音 ``vo_<单位>_<编号>`` 数量大(星骑士 5.2 万条),只取 ``vo``
    # 会把 10.5 MB 重新塞回每个引用图鉴语音的章节;按第二段再分一层。
    if prefix == "vo" and len(parts) > 1:
        candidate = f"vo-{parts[1]}"
        if _VOICE_SELECTOR.fullmatch(candidate):
            return candidate
    return prefix if _VOICE_SELECTOR.fullmatch(prefix) else VOICE_FALLBACK_SELECTOR


def _safe_rel(path: Any, where: str) -> str:
    """校验 ``files[].path`` 是安全的相对 POSIX 路径。

    观看层会把它拼成 URL(``entryUrl``),所以反斜杠、冒号、空段、``.``/``..``
    一律拒绝 —— 这类路径在浏览器里会变成越界地址。

    Args:
        path: 条目的 ``files[].path``。
        where: 出错时用来定位的条目 key。

    Returns:
        str: 原样返回的路径。

    Raises:
        ViewIndexError: 不是非空字符串,或含不安全成分。

    复杂度:
        时间 O(路径长度),空间 O(段数)。
    """
    if not isinstance(path, str) or not path:
        raise ViewIndexError(f"{where}: files[].path 必须是非空字符串")
    if "\\" in path or ":" in path or any(part in ("", ".", "..") for part in path.split("/")):
        raise ViewIndexError(f"{where}: files[].path 不是安全的相对路径: {path}")
    return path


def _field(row: Any, name: str) -> Any:
    """读取条目字段，映射与索引数据类走各自最快的路径。

    观看层分片每代都要遍历全部条目；``IndexEntry.to_dict`` 会递归
    ``dataclasses.asdict``，对二十多万条索引是数秒级的纯开销。这里对核心
    数据类直接读属性，只在调用方传入映射时才走 ``get``。

    Args:
        row: 条目或文件记录(映射 / ``IndexEntry`` / ``LibraryFile``)。
        name: 字段名。

    Returns:
        Any: 字段值；缺失时为 ``None``。

    Raises:
        ViewIndexError: 入参不是支持的映射或数据类。

    复杂度:
        时间/空间 O(1)。
    """
    if isinstance(row, Mapping):
        return row.get(name)
    if isinstance(row, (schema.IndexEntry, schema.LibraryFile)):
        return getattr(row, name, None)
    raise ViewIndexError(
        f"索引入口既不是映射也没有 to_dict: {type(row).__name__}"
    )


def slim_entry(entry: Any) -> dict[str, Any]:
    """把一条索引条目裁成观看层读取的字段。

    Args:
        entry: 代际索引里的一条条目(``IndexEntry`` 或映射)。

    Returns:
        dict: ``key`` / ``kind`` / ``group`` / ``tags`` / ``files``(只含 ``role``
        与 ``path``);``kind`` 已按 :func:`safe_kind` 收窄。

    Raises:
        ViewIndexError: 缺 ``key``,或文件路径不安全。

    复杂度:
        时间 O(文件数),空间同阶。
    """
    key = _field(entry, "key")
    if not isinstance(key, str) or not key:
        raise ViewIndexError(f"索引条目缺 key: {entry!r}")
    files = []
    for item in _field(entry, "files") or []:
        files.append(
            {
                "role": str(_field(item, "role") or ""),
                "path": _safe_rel(_field(item, "path"), key),
            }
        )
    return {
        "key": key,
        "kind": safe_kind(_field(entry, "kind")),
        "group": str(_field(entry, "group") or ""),
        "tags": [str(tag) for tag in (_field(entry, "tags") or [])],
        "files": files,
    }


def build_shards(
    entries: Iterable[Any],
    *,
    game: str,
    generation: str,
    asset_version: str = "",
    split_voice: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """按 ``kind`` 生成分片文档与分片清单。

    空类别不产出文件(``counts.kinds`` 里也不记),避免出现一堆 0 条目的空分片。
    条目在同一分片内保持索引原顺序;分片之间按类别名排序,保证同一份索引每次
    生成的字节稳定。

    Args:
        entries: 代际索引的条目(``IndexEntry`` 或映射)。
        game: 游戏 id。
        generation: 代际 id。
        asset_version: 源资源版本;空串时不写该字段。
        split_voice: 是否按前缀拆语音;``None`` 按条目数与前缀平均条数自动判断。

    Returns:
        dict: ``{文件名: 文档}``,文件名形如 ``"index.json"`` / ``"chara.json"``;
        ``voice`` 拆成 ``voice-<prefix>.json``,其余是各 ``kind`` 的分片。
        ``index.json`` 是分片清单。

    Raises:
        ViewIndexError: 任一条目结构不符。

    复杂度:
        时间 O(条目数 + 文件数),空间 O(条目数 + 文件数)。
    """
    buckets: dict[str, list[dict[str, Any]]] = {}
    meta: dict[str, tuple[str, str | None]] = {}
    voice_rows: list[dict[str, Any]] = []
    total = 0
    for raw in entries:
        entry = slim_entry(raw)
        total += 1
        if entry["kind"] == VOICE_KIND:
            voice_rows.append(entry)
            continue
        filename = f"{entry['kind']}.json"
        buckets.setdefault(filename, []).append(entry)
        meta[filename] = (entry["kind"], None)

    selectors = {voice_selector(entry["key"]) for entry in voice_rows}
    if split_voice is None:
        # 只在「前缀确实归并了多条音轨」时拆;一条一前缀的库保持整片。
        split_voice = (
            len(voice_rows) >= VOICE_SPLIT_MIN_ENTRIES
            and len(selectors) > 1
            and len(selectors) * VOICE_SPLIT_MIN_PER_SELECTOR <= len(voice_rows)
        )
    if split_voice:
        for entry in voice_rows:
            voice_prefix = voice_selector(entry["key"])
            filename = f"{VOICE_KIND}-{voice_prefix}.json"
            buckets.setdefault(filename, []).append(entry)
            meta[filename] = (VOICE_KIND, voice_prefix)
    elif voice_rows:
        buckets[f"{VOICE_KIND}.json"] = voice_rows
        meta[f"{VOICE_KIND}.json"] = (VOICE_KIND, None)

    base: dict[str, Any] = {"schema": SCHEMA, "game": game, "generation": generation}
    if asset_version:
        base["source_asset_version"] = asset_version

    shards: list[dict[str, Any]] = []
    docs: dict[str, dict[str, Any]] = {}
    kinds: dict[str, int] = {}
    for filename in sorted(buckets):
        kind, selector = meta[filename]
        rows = buckets[filename]
        doc = {**base, "kind": kind, "entries": rows}
        declaration = {"kind": kind, "file": filename, "entries": len(rows)}
        if selector is not None:
            doc["selector"] = selector
            declaration["selector"] = selector
        docs[filename] = doc
        shards.append(declaration)
        kinds[kind] = kinds.get(kind, 0) + len(rows)

    docs[MANIFEST_NAME] = {
        **base,
        "counts": {"entries": total, "kinds": kinds},
        "shards": shards,
    }
    return docs


def encode_shards(shards: Mapping[str, Mapping[str, Any]]) -> list[tuple[str, bytes]]:
    """把分片文档序列化成 ``(相对路径, 字节)``,路径以 :data:`VIEW_DIR` 开头。

    紧凑序列化(无缩进、保留中文):分片是给浏览器解析的,不是给人读的,行数越少
    越小;同源服务还会再 gzip 一次。

    Args:
        shards: :func:`build_shards` 的结果。

    Returns:
        list[tuple[str, bytes]]: ``("view/chara.json", b"...")`` 形式的列表,顺序
        为分片清单在前、其余按文件名排序。

    复杂度:
        时间 O(总正文大小),空间同阶。
    """
    ordered = [MANIFEST_NAME, *sorted(name for name in shards if name != MANIFEST_NAME)]
    return [
        (
            f"{VIEW_DIR}/{name}",
            json.dumps(shards[name], ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )
        for name in ordered
    ]


def read_shard_manifest(view_dir: str | Path) -> dict[str, Any] | None:
    """读一个代际的 ``view/index.json`` 并校验身份字段。

    **只在三个身份字段都对得上时才返回文档**:路径存在但内容不完整(写坏的、
    手改的)按"没有分片"处理,让观看层退回完整索引,而不是拿半份分片当全量。

    Args:
        view_dir: 代际内的 ``view/`` 目录。

    Returns:
        dict | None: 分片清单;目录/文件不存在、不是合法 JSON、``schema`` 不兼容或
        ``shards`` 不是数组时返回 ``None``。

    Raises:
        OSError: 文件存在但读不出来(权限等)—— 与"没有分片"是两回事,不掩盖。

    复杂度:
        时间 O(清单大小),空间同阶。
    """
    path = Path(view_dir) / MANIFEST_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    if not isinstance(doc.get("shards"), list):
        return None
    return doc


def _public_shard(shard: Any) -> tuple[str, str, str | None] | None:
    """校验一条分片声明并取出 ``(kind, file, selector)``。

    文件名规则:

    - 普通类别必须是 ``<kind>.json``;
    - ``voice`` 可以是旧式整片 ``voice.json``(``selector`` 为 ``None``),
      也可以是 ``voice-<selector>.json``,此时声明里的 ``selector`` 必须与
      文件名一致。

    Args:
        shard: 清单里的一条分片声明。

    Returns:
        tuple | None: 合法时返回 ``(kind, file, selector)``;不合法返回 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    if not isinstance(shard, dict):
        return None
    kind, name, selector = shard.get("kind"), shard.get("file"), shard.get("selector")
    if not isinstance(kind, str) or kind != safe_kind(kind) or not isinstance(name, str):
        return None
    if kind == VOICE_KIND:
        match = VOICE_FILE.fullmatch(name)
        if match is not None:
            if not isinstance(selector, str) or selector != match.group(1):
                return None
            return kind, name, selector
        if name == f"{kind}.json":
            return kind, name, None
        return None
    if name != f"{kind}.json":
        return None
    return kind, name, None


def shard_files(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """从分片清单里筛出真正可用的分片声明。

    清单来自磁盘,按不可信输入处理:``file`` 必须恰好是 ``<kind>.json``,不允许
    拼目录或越界 —— 观看层会拿它拼 URL。

    Args:
        manifest: :func:`read_shard_manifest` 的结果。

    Returns:
        list[dict[str, Any]]: ``{"kind", "file", "entries"}`` 列表,语音子分片
        另带 ``selector``;顺序沿用清单。

    复杂度:
        时间 O(分片数),空间同阶。
    """
    result = []
    for shard in manifest.get("shards") or []:
        public = _public_shard(shard)
        if public is None:
            continue
        kind, filename, selector = public
        count = shard.get("entries")
        row = {
            "kind": kind,
            "file": filename,
            "entries": count if isinstance(count, int) and count >= 0 else 0,
        }
        if selector is not None:
            row["selector"] = selector
        result.append(row)
    return result


def total_entries(manifest: Mapping[str, Any], shards: Sequence[Mapping[str, Any]]) -> int:
    """分片清单里的条目总数(清单字段不可信时按分片求和)。

    Args:
        manifest: 分片清单。
        shards: :func:`shard_files` 的结果。

    Returns:
        int: 条目总数。

    复杂度:
        时间 O(分片数),空间 O(1)。
    """
    counts = manifest.get("counts")
    if isinstance(counts, dict):
        value = counts.get("entries")
        if isinstance(value, int) and value >= 0:
            return value
    return sum(int(shard["entries"]) for shard in shards)
