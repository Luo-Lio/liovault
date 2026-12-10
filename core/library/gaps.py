"""缺口归因报告。

**解决什么问题**:``/stats.json`` 只报「这一代有多少条缺口」,但说不出每条
为什么缺。要决定「值不值得再采一次」,必须先分清是源站压根没有、还是我们的
导出规则没覆盖、还是当次采集没落地。

判定不看采集时的日志(那东西随进程消失),只看**现在还能查到的证据**:

1. 索引自带的闭包问题(``closure_issues`` / 悬空 ``depends_on``);
2. ``source_bundles`` 里的包是否还在本地缓存;
3. 包里的对象表里有没有这条要的对象,以及它是什么类型;
4. (``deep``)对象能不能取出非空字节。

对应八种归因,顺序即判定优先级::

    closure-broken    依赖闭包断裂   索引自己说闭包没解完 / 依赖的 key 不在索引里
    download-failed   下载失败       索引引用的包不在本地缓存
    unreadable-bundle 包不可读       包在,但解析失败(坏包 / 格式不认识)
    rule-gap          规则漏采       对象在包里,但类型不在导出规则覆盖范围内
    source-missing    源站没有       包里找不到这个对象名
    verify-mismatch   校验不符       deep:对象在、类型可导,但取不出非空字节
    not-captured      采集未落地     deep:对象在、字节也取得到,索引里却没有文件
    needs-deep        待深查         shallow:对象在且可导,没做字节校验,不敢断言

``needs-deep`` 是**故意留的空档**:浅层模式只能证明「对象在」,证明不了「当时
为什么没落地」。不猜,交给 ``deep`` 再跑一遍。

分层:本模块不 import 任何第三方库 —— 包读取器由调用方注入
(:class:`BundleReader`),默认实现用 UnityPy 的那个在
``collector.unity.read_bundle``。这样归因逻辑可以脱离真包离线测试。
"""

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from core.library.layout import active_index_path
from core.library.manifest import read_manifest

#: 归因键 → 中文标签(顺序即报告里的展示顺序,也即判定优先级)。
REASONS: dict[str, str] = {
    "closure-broken": "依赖闭包断裂",
    "download-failed": "下载失败",
    "unreadable-bundle": "包不可读",
    "rule-gap": "规则漏采",
    "source-missing": "源站没有",
    "verify-mismatch": "校验不符",
    "not-captured": "采集未落地",
    "needs-deep": "待深查",
}

#: 判定优先级(与 :data:`REASONS` 的键顺序一致,单独导出便于断言)。
REASON_ORDER: tuple[str, ...] = tuple(REASONS)

#: 导出规则覆盖的对象类型(与 ``collector.unity.EXPORTABLE_ROLES`` 对应)。
EXPORTABLE_TYPES = frozenset({"Texture2D", "TextAsset", "AudioClip"})

#: 文档格式版本。
SCHEMA = 1

#: 单条 detail 的最大字符数:包名列表可能很长,报告不该被它撑爆。
DETAIL_LIMIT = 200


@dataclass(frozen=True)
class BundleScan:
    """一个包的扫描结果。

    Attributes:
        objects: 对象名 → 类型名列表(同名可能有多个类型)。
        blobs: 对象名 → 取到的非空字节;浅层模式为空表。
        error: 空串表示扫描成功;非空是失败原因(坏包、解析异常)。
    """

    objects: dict[str, list[str]] = field(default_factory=dict)
    blobs: dict[str, bytes] = field(default_factory=dict)
    error: str = ""


#: 包读取器:``(包路径, 需要取字节的对象名集合) -> BundleScan``。
#: 抛异常不要求调用方处理 —— :func:`scan_package` 会兜住并转成 ``error``。
BundleReader = Callable[[Path, frozenset[str]], BundleScan]


class GapReportError(RuntimeError):
    """归因报告无法生成:游戏未安装、索引读不出、缓存目录不存在等。"""


def entry_stem(key: str) -> str:
    """条目 key 的包内对象名(取末段文件名并去掉扩展名)。

    与 ``collector.unity._extract`` 的匹配口径一致:包内对象名按它比对。

    Args:
        key: 索引条目的 key(形如 ``Assets/.../EM_001_Atlas.asset``)。

    Returns:
        str: ``"EM_001_Atlas"``;key 为空时返回空串。

    复杂度:
        时间/空间 O(key 长度)。
    """
    tail = key.rsplit("/", 1)[-1]
    return tail.split(".", 1)[0]


def _label_of(reason: str) -> str:
    """归因键的中文标签(未知键原样返回,便于发现口径漂移)。

    Args:
        reason: 归因键。

    Returns:
        str: 中文标签。

    复杂度:
        时间/空间 O(1)。
    """
    return REASONS.get(reason, reason)


def _short(items: Iterable[str], limit: int = 3) -> str:
    """把一组名字拼成一句短说明(最多 ``limit`` 个,超出标"等 N 个")。

    Args:
        items: 名字序列。
        limit: 最多列几个。

    Returns:
        str: 形如 ``"a.bundle b.bundle 等 5 个"``。

    复杂度:
        时间 O(条目数),空间 O(1)。
    """
    values = list(items)
    head = " ".join(values[:limit])
    if len(values) > limit:
        head += f" 等 {len(values)} 个"
    return head[:DETAIL_LIMIT]


def scan_package(
    path: Path, stems: frozenset[str], *, reader: BundleReader
) -> BundleScan:
    """扫描一个包;读取器的任何异常都转成 ``error``,不向上抛。

    单包坏掉不该让整份报告失败 —— 那正好是 ``unreadable-bundle`` 要报的事实。

    Args:
        path: 包文件路径。
        stems: 本包里需要取字节的对象名集合(浅层传空集)。
        reader: 包读取器。

    Returns:
        BundleScan: 扫描结果;读取器抛异常时 ``objects`` 为空且 ``error`` 非空。

    复杂度:
        由读取器决定(通常 O(包大小))。
    """
    try:
        return reader(path, stems)
    except OSError as exc:
        return BundleScan(error=f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        return BundleScan(error=f"{type(exc).__name__}: {exc}")


def _match_objects(scan: BundleScan, stem: str) -> tuple[list[str], bool]:
    """在包的对象表里找这条要的对象。

    先精确匹配;精确不到再用前缀匹配(导出侧对 atlas/skel 就是这么做的),
    前缀命中会在 detail 里标明,避免把它当成精确命中。

    Args:
        scan: 包扫描结果。
        stem: 目标对象名。

    Returns:
        tuple[list[str], bool]: ``(类型名列表, 是否前缀匹配)``;找不到时为空列表。

    复杂度:
        时间 O(对象数 × 名字长度)。
    """
    types = scan.objects.get(stem)
    if types:
        return list(types), False
    for name, kinds in scan.objects.items():
        if name.startswith(stem):
            return list(kinds), True
    return [], False


def classify_entry(
    entry: Mapping,
    *,
    key_set: frozenset[str],
    scans: Mapping[str, BundleScan],
    deep: bool,
) -> tuple[str, str]:
    """给一条缺口条目归因。

    判定顺序即 :data:`REASON_ORDER` 的前六项(``needs-deep`` 只是浅层模式的
    兜底,不参与优先级竞争)。

    Args:
        entry: 索引里的一条条目(``complete`` 不为真)。
        key_set: 索引里全部条目的 key 集合(判悬空依赖用)。
        scans: 包名 → 该包的扫描结果。
        deep: 是否深挖(决定「对象在」之后能否断言字节是否可取)。

    Returns:
        tuple[str, str]: ``(归因键, detail)``。

    复杂度:
        时间 O(依赖数 + 包数 × 对象数)。
    """
    issues = [str(item) for item in (entry.get("closure_issues") or []) if str(item).strip()]
    if issues:
        return "closure-broken", _short(issues)
    dangling = [str(dep) for dep in (entry.get("depends_on") or []) if str(dep) not in key_set]
    if dangling:
        return "closure-broken", "依赖不在索引里: " + _short(dangling)

    names = [
        str(ref.get("name") or "")
        for ref in (entry.get("source_bundles") or [])
        if str(ref.get("name") or "")
    ]
    if not names:
        # 没有包引用 = 清单没告诉我们要去哪找;按源站缺失报,不猜成下载失败。
        return "source-missing", "条目没有 source_bundles"
    absent = [name for name in names if name not in scans]
    if absent:
        return "download-failed", "包不在本地缓存: " + _short(absent)

    stems = entry_stem(str(entry.get("key") or ""))
    found: list[tuple[str, str]] = []  # (类型名, 包名)
    prefix_hit = False
    errors: list[str] = []
    for name in names:
        scan = scans[name]
        if scan.error:
            errors.append(name)
            continue
        kinds, is_prefix = _match_objects(scan, stems)
        prefix_hit = prefix_hit or is_prefix
        found.extend((kind, name) for kind in kinds)

    if not found:
        if errors:
            return "unreadable-bundle", "包解析失败: " + _short(errors)
        return "source-missing", f"包里没有 {stems or '(空 key)'}"

    exportable = [kind for kind, _ in found if kind in EXPORTABLE_TYPES]
    if not exportable:
        kinds_text = _short(sorted({kind for kind, _ in found}))
        # 前缀命中要标明:它证明"包里有同前缀的兄弟对象",不等于"这条要的对象在"。
        # 报告里靠这个标记才能区分"确认漏采"与"疑似漏采"。
        suffix = "(前缀匹配)" if prefix_hit else ""
        return "rule-gap", f"对象类型不在导出规则内: {kinds_text}{suffix}"
    if not deep:
        suffix = "(前缀匹配)" if prefix_hit else ""
        return "needs-deep", f"对象在包内{suffix},未做字节校验"

    # deep:看命中的包里能不能取出非空字节。
    blobs = [scan.blobs.get(stems) for name in names for scan in (scans[name],)]
    got = [blob for blob in blobs if blob]
    if got:
        return "not-captured", f"对象可取字节 {len(got[0])} B,索引里没有文件"
    if errors:
        return "unreadable-bundle", "包解析失败: " + _short(errors)
    return "verify-mismatch", "对象在包里,但取不到非空字节"


def _now_iso() -> str:
    """当前 UTC 时间的秒级 ISO8601 字符串。

    Returns:
        str: 形如 ``"2026-11-03T10:00:00Z"``。

    复杂度:
        时间/空间 O(1)。
    """
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan_gaps(
    index_entries: Sequence[Mapping],
) -> tuple[list[Mapping], frozenset[str]]:
    """从索引条目里分出缺口条目与全部 key 集合。

    缺口口径与 ``/stats.json`` 完全一致:``complete`` 不为 ``True`` 就算。

    Args:
        index_entries: 索引的 ``entries``。

    Returns:
        tuple[list[Mapping], frozenset[str]]: ``(缺口条目, 全部 key 集合)``。

    复杂度:
        时间 O(条目数),空间 O(条目数)。
    """
    keys = frozenset(str(entry.get("key") or "") for entry in index_entries)
    gaps = [entry for entry in index_entries if entry.get("complete") is not True]
    return gaps, keys


def _packages_of(gaps: Sequence[Mapping]) -> dict[str, set[str]]:
    """把缺口条目按包聚合,并归纳每个包需要取字节的对象名。

    Args:
        gaps: 缺口条目。

    Returns:
        dict[str, set[str]]: 包名 → 该包里需要取字节的对象名(浅层模式也照收,
        由读取器决定要不要真取)。

    复杂度:
        时间 O(缺口数 × 每条包数),空间同阶。
    """
    packages: dict[str, set[str]] = {}
    for entry in gaps:
        stem = entry_stem(str(entry.get("key") or ""))
        for ref in entry.get("source_bundles") or []:
            name = str(ref.get("name") or "")
            if name:
                packages.setdefault(name, set()).add(stem)
    return packages


def build_gap_report(
    library_root: str | Path,
    game: str,
    *,
    bundle_dir: str | Path,
    reader: BundleReader,
    index_path: str | Path | None = None,
    deep: bool = False,
    sample_limit: int = 20,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict:
    """生成一份缺口归因报告。

    Args:
        library_root: 库根目录。
        game: 游戏 id。
        bundle_dir: bundle 缓存目录(``.../cache/<game>/bundle``)。
        reader: 包读取器(见 :data:`BundleReader`)。
        index_path: 显式指定索引文件;``None`` 表示按 ``manifest.json`` 找当前索引。
        deep: 是否深挖到字节层(慢,但对 ``needs-deep`` 给出结论)。
        sample_limit: 每类归因保留的样例条数。
        on_progress: 每扫完一个包回调 ``(已完成, 总数)``,用于命令行进度。

    Returns:
        dict: 可直接 JSON 落盘的报告(结构见模块说明与 :func:`compare_reports`)。

    Raises:
        GapReportError: 找不到当前索引、索引读不出、缓存目录不存在。

    复杂度:
        时间 O(缺口数 + 包大小合计),空间 O(包表 + 缺口数)。
    """
    root = Path(library_root)
    index_file = Path(index_path) if index_path else _active_index(root, game)
    try:
        document = json.loads(index_file.read_text(encoding="utf-8"))
    except OSError as exc:
        raise GapReportError(f"索引读不出: {index_file}({exc})") from exc
    except ValueError as exc:
        raise GapReportError(f"索引不是合法 JSON: {index_file}({exc})") from exc
    entries = document.get("entries") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise GapReportError(f"索引没有 entries 数组: {index_file}")

    cache = Path(bundle_dir)
    if not cache.is_dir():
        raise GapReportError(f"bundle 缓存目录不存在: {cache}")

    gaps, key_set = plan_gaps(entries)
    packages = _packages_of(gaps)

    # 按包扫一遍:成千上万条缺口往往只涉及少量包,逐条解析会把同一包读几十遍。
    scans: dict[str, BundleScan] = {}
    total = len(packages)
    for position, name in enumerate(sorted(packages), start=1):
        stems = frozenset(packages[name]) if deep else frozenset()
        scans[name] = scan_package(cache / name, stems, reader=reader)
        if on_progress is not None:
            on_progress(position, total)

    counts: dict[str, int] = dict.fromkeys(REASON_ORDER, 0)
    by_kind: dict[str, dict[str, int]] = {}
    samples: dict[str, list[dict]] = {reason: [] for reason in REASON_ORDER}
    for entry in gaps:
        reason, detail = classify_entry(entry, key_set=key_set, scans=scans, deep=deep)
        counts[reason] = counts.get(reason, 0) + 1
        kind = str(entry.get("kind") or "other")
        row = by_kind.setdefault(kind, {})
        row[reason] = row.get(reason, 0) + 1
        bucket = samples.setdefault(reason, [])
        if len(bucket) < sample_limit:
            bucket.append(
                {
                    "key": str(entry.get("key") or ""),
                    "kind": kind,
                    "group": str(entry.get("group") or ""),
                    "reason": reason,
                    "detail": detail,
                }
            )

    total_gaps = len(gaps)
    reasons_doc = {
        reason: {
            "label": _label_of(reason),
            "entries": counts.get(reason, 0),
            "kinds": {kind: row[reason] for kind, row in by_kind.items() if row.get(reason)},
            "share": round(counts.get(reason, 0) / total_gaps, 4) if total_gaps else 0.0,
        }
        for reason in REASON_ORDER
        if counts.get(reason, 0)
    }
    unreadable = sorted(name for name, scan in scans.items() if scan.error)
    return {
        "schema": SCHEMA,
        "game": game,
        "generation": str(document.get("generation") or ""),
        "generatedAt": _now_iso(),
        "mode": "deep" if deep else "shallow",
        # 写进报告而不是留给读者猜:样例被截断时要能和 entries 一比就看出来。
        "sampleLimit": sample_limit,
        "inputs": {
            "libraryRoot": str(root),
            "index": str(index_file),
            "bundleDir": str(cache),
        },
        "method": {
            "reasons": dict(REASONS),
            "order": list(REASON_ORDER),
            "exportableTypes": sorted(EXPORTABLE_TYPES),
            "notes": [
                "缺口口径与 /stats.json 一致：complete 不为 true 即算缺口",
                "判定只看现存证据：索引闭包信息、包是否在缓存、包内对象表（deep 再看字节）",
                "needs-deep 是浅层模式的保留档：对象在包里但没做字节校验，不下结论",
                "同一对象名精确匹配优先，其次按前缀匹配（detail 会标注）",
            ],
        },
        "totals": {
            "entries": len(entries),
            "complete": len(entries) - total_gaps,
            "gaps": total_gaps,
            "packages": total,
            "packagesUnreadable": len(unreadable),
            "reasons": {reason: counts[reason] for reason in REASON_ORDER if counts.get(reason)},
        },
        "reasons": reasons_doc,
        "byKind": by_kind,
        "samples": {reason: rows for reason, rows in samples.items() if rows},
        "unreadablePackages": unreadable[:50],
    }


def _active_index(root: Path, game: str) -> Path:
    """按 ``manifest.json`` 定位活树版本化索引或兼容的旧索引。

    Args:
        root: 库根目录。
        game: 游戏 id。

    Returns:
        Path: 清单指定的当前索引文件。

    Raises:
        GapReportError: 清单缺失、读不出,或该游戏没有当前索引。

    复杂度:
        时间 O(清单大小),空间同阶。
    """
    try:
        current = read_manifest(root)
    except OSError as exc:
        raise GapReportError(f"库清单读不出: {root / 'manifest.json'}({exc})") from exc
    except (ValueError, TypeError) as exc:
        raise GapReportError(f"库清单格式不合法: {root / 'manifest.json'}({exc})") from exc
    if current is None:
        raise GapReportError(f"库清单读不出: {root / 'manifest.json'}(文件不存在)")
    row = next((item for item in (current.games if current else []) if item.id == game), None)
    if row is None or not row.generation:
        raise GapReportError(f"清单里没有 {game} 的当前索引: {root / 'manifest.json'}")
    try:
        return active_index_path(root, game, manifest=current)
    except (OSError, ValueError) as exc:
        raise GapReportError(f"激活索引路径无法解析: {game}({exc})") from exc


def compare_reports(current: Mapping, previous: Mapping) -> dict:
    """比较两份报告的归因总数,算出增减。

    只比 ``reasons`` 的总数:条目级 diff 需要保留全量明细,与"单份报告 +
    ``--compare``"的定位不符。

    Args:
        current: 本次报告。
        previous: 上一次报告。

    Returns:
        dict: ``{"baseline": {generation, generatedAt, mode}, "delta": {reason:
        {"before", "after", "change"}}, "totalChange": int}``。

    Raises:
        GapReportError: 两份报告的游戏不同(跨游戏比较没有意义)。

    复杂度:
        时间 O(归因数),空间同阶。
    """
    if previous.get("game") != current.get("game"):
        raise GapReportError(
            f"两份报告的游戏不同: {previous.get('game')!r} vs {current.get('game')!r}"
        )
    before = dict.fromkeys(REASON_ORDER, 0)
    for reason, row in (previous.get("reasons") or {}).items():
        if isinstance(row, dict) and isinstance(row.get("entries"), int):
            before[reason] = row["entries"]
    after = dict.fromkeys(REASON_ORDER, 0)
    for reason, row in (current.get("reasons") or {}).items():
        if isinstance(row, dict) and isinstance(row.get("entries"), int):
            after[reason] = row["entries"]
    delta = {
        reason: {
            "label": _label_of(reason),
            "before": before[reason],
            "after": after[reason],
            "change": after[reason] - before[reason],
        }
        for reason in REASON_ORDER
        if before[reason] or after[reason]
    }
    return {
        "baseline": {
            "generation": previous.get("generation"),
            "generatedAt": previous.get("generatedAt"),
            "mode": previous.get("mode"),
        },
        "delta": delta,
        "totalChange": sum(row["change"] for row in delta.values()),
    }
