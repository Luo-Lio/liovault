"""合成 ``/stats.json``:主页游戏卡片的真实统计。

从**当前索引**的 ``index.json`` 统计各 kind 条目数、文件数;占用字节走
**唯一占用**:对游戏活树(旧布局为该游戏的全部代际目录)按
``(st_dev, st_ino)`` 去重——硬链接共享 inode 的文件不重复计数,数字就是这块库
在磁盘上的真实占用。更新时间 = 当前索引的 mtime(采集发布即刷新)。

索引完整性同样**只认磁盘索引**:``complete`` 的口径是「条目非空,
且没有**可导出条目**缺文件」。Unity 编辑期的数据资产(``.asset`` / ``.mat`` /
``.prefab`` / ``.anim`` / ``.controller``)按设计不产出文件,只有在**同一目录**下
这类扩展名从没有过文件时才归入 ``metadata`` 单独计数,不算缺口;上游给了
``closure_issues`` 的条目一律照缺口报。按目录而不是按全局扩展名判定,是因为
同一种扩展名在不同目录下的导出规则不同:星骑士只有 ``Adventure/Effects/AE_*``
的预制体会导出粒子文档,别处的 UI 预制体仍是编辑期数据。缺口按条目数出来,
并按 kind 归类、给出前若干条样例供首页展开。清单里的 ``complete`` 只是发布
那一刻的快照,不作为本文件的依据。

index(9.9MB)按 ``(路径, mtime, size)`` 记忆化;目录扫描按游戏树(旧布局为
``generations/<game>``)目录 mtime 记忆化(目录内容只在发布时变化,命中即零成本)。

缓存按**路径**分条保留(不是一个位置来回踩),因此同一请求里三个游戏互不
驱逐;扫描结果另存一份磁盘缓存(用户数据目录),服务重启后首次请求也能命中,
不必重新扫几十万文件。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from core.fsutil import atomic_write_text
from core.library.layout import active_game_root, active_index_path
from core.library.manifest import read_manifest
from core.library.schema import IncompatibleLibrary
from core.paths import APP_DIR_NAME

#: 文档格式版本。
SCHEMA = 1

#: 主页统计的 kind 白名单(顺序即展示序);其余 kind 归入 other 合计。
KIND_ORDER = ("story", "chara", "voice", "bgm", "se", "bg", "cutin", "anim", "icon", "picturebook", "font", "ui")

#: 目录路径 → (目录 mtime_ns, 唯一字节数)。按路径分条,跨游戏共存。
_unique_cache: dict[str, tuple[int, int]] = {}

#: 扫描串行锁:启动预热与首个请求并发时只扫一遍。
_scan_lock = threading.Lock()

#: index 解析串行锁:预热与首个 /stats.json 请求同时未命中时只解析一次。
_index_lock = threading.Lock()

#: index 路径 → (index mtime_ns, index size, 统计)。同上,按路径分条。
_index_cache: dict[str, tuple[int, int, dict]] = {}

#: 磁盘缓存(跨进程):``{目录路径: {"mtime_ns", "bytes"}}``;``None`` 表示尚未读取。
_disk_cache: dict[str, dict] | None = None

#: 磁盘缓存文件名(放在与 ``settings.json`` 相同的应用数据目录)。
DISK_CACHE_NAME = "stats-cache.json"

#: 缺口样例的单次条数上限:星骑士一代上万条缺口,接口只给"看得懂的一页";
#: 完整清单与原因归因由独立报告承担,这里不重复搬运。
GAP_SAMPLE_LIMIT = 200

#: 单条样例原因的最大字符数:``closure_issues`` 是上游给的自由文本,可能很长。
GAP_REASON_LIMIT = 200

#: 上游没给原因时的兜底文案(不猜具体缺失素材名)。
GAP_REASON_UNKNOWN = "未标注原因"

#: 序列化数据资产的扩展名。采集器按设计不把它们导出成文件(它们是预制件、
#: 材质、动画控制器等编辑期数据),所以「零文件」不代表可播放内容缺失。
#: 仅当**同一代际里没有任何该扩展名条目带文件**时才这么判定:像素深渊的
#: ``.prefab`` 会被导出成特效文档,那边缺文件的预制件仍是真缺口。
METADATA_EXTENSIONS = frozenset({"asset", "mat", "prefab", "anim", "controller"})


def _gap_reason(entry: dict) -> str:
    """取一条缺口条目的原因文本(``closure_issues`` 去空后拼接)。

    Args:
        entry: 索引里的一条条目(已确认 ``complete`` 不为真)。

    Returns:
        str: 原因文本;上游没给原因时返回 :data:`GAP_REASON_UNKNOWN`。

    复杂度:
        时间 O(问题条数 × 文本长度),空间同阶。
    """
    issues = entry.get("closure_issues")
    if isinstance(issues, list):
        texts = [str(item).strip() for item in issues if str(item).strip()]
        if texts:
            return "; ".join(texts)[:GAP_REASON_LIMIT]
    return GAP_REASON_UNKNOWN


def _entry_extension(entry: dict) -> str:
    """取条目 key 的小写扩展名(不带点);没有扩展名时返回空串。

    Args:
        entry: 索引条目。

    Returns:
        str: 例如 ``"asset"``;``Assets/a/b`` 这类无扩展名的 key 返回 ``""``。

    复杂度:
        时间 O(key 长度),空间同阶。
    """
    name = str(entry.get("key") or "").rsplit("/", 1)[-1]
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _entry_directory(entry: dict) -> str:
    """取条目 key 的目录部分(不含文件名)。

    缺口口径按「扩展名 + 目录」成对判断:同一种扩展名在不同目录下可能有不同
    的导出规则(星骑士只有 ``Adventure/Effects/AE_*`` 的预制体会导出特效文档,
    其余目录的预制体仍是编辑期数据)。

    Args:
        entry: 索引条目。

    Returns:
        str: 例如 ``"Assets/a/b"``;没有斜杠时返回空串。

    复杂度:
        时间 O(key 长度),空间同阶。
    """
    key = str(entry.get("key") or "")
    return key.rsplit("/", 1)[0] if "/" in key else ""


def _has_files(entry: dict) -> bool:
    """条目是否至少带一个文件对象。

    ``files`` 缺字段、为空数组、或全是非字典项(结构不符)都算没有文件。

    复杂度:
        时间 O(文件数),空间 O(1)。
    """
    return any(isinstance(item, dict) for item in entry.get("files") or [])


def _has_gap_text(entry: dict) -> bool:
    """条目是否带非空 ``closure_issues``(上游已说明缺的原因)。

    复杂度:
        时间 O(问题数 × 文本长度),空间 O(1)。
    """
    issues = entry.get("closure_issues")
    if not isinstance(issues, list):
        return False
    return any(str(item).strip() for item in issues)


def _is_metadata_entry(entry: dict, exported_files: set[tuple[str, str]]) -> bool:
    """判断一条缺文件条目是否属于「设计上不导出」的编辑期数据。

    四个条件同时成立才算:扩展名在 :data:`METADATA_EXTENSIONS` 内、**同一目录**
    里没有同扩展名的条目带过文件(否则说明那条游戏的导出口径会产出它)、条目
    没有文件、不完整的原因不是闭包问题(上游给了原因就不能按设计性缺口吞掉)。

    只看全局扩展名会把整类数据判错:星骑士的 ``Adventure/Effects`` 里只有
    ``AE_*`` 特效预制体导出文件,别处的 UI 预制体仍属编辑期数据;若按扩展名
    全局判定,一条特效导出成功后上万条 UI 预制体都会变成"缺口"。

    Args:
        entry: 索引条目(调用方已确认它 ``complete`` 不为真)。
        exported_files: 本代际里带文件的条目所占的 ``(扩展名, 目录)`` 集合。

    Returns:
        bool: ``True`` 表示按元数据记,不算可播内容缺口。

    复杂度:
        时间 O(1),空间 O(1)。
    """
    extension = _entry_extension(entry)
    return (
        extension in METADATA_EXTENSIONS
        and (extension, _entry_directory(entry)) not in exported_files
        and not _has_files(entry)
        and not _has_gap_text(entry)
    )


def _disk_cache_path() -> Path | None:
    """返回磁盘缓存文件路径;取不到可写根目录时为 ``None``。

    环境变量 ``DSV_STATS_CACHE_DIR`` 可改写缓存目录(测试用来隔离,不写用户目录)。

    Returns:
        Path | None: ``<用户数据目录>/dmm-story-vault/stats-cache.json``。

    复杂度:
        时间/空间 O(1)。
    """
    override = os.environ.get("DSV_STATS_CACHE_DIR")
    if override:
        return Path(override) / DISK_CACHE_NAME
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    root = Path(base) if base else Path.home() / ".local" / "share"
    try:
        return root / APP_DIR_NAME / DISK_CACHE_NAME
    except (OSError, ValueError):
        return None


def _load_disk_cache() -> dict[str, dict]:
    """读取磁盘缓存(只读一次);损坏或不可读按空缓存处理。

    条目在目录已不存在时丢弃,避免长期累积无用路径。

    Returns:
        dict[str, dict]: 目录路径 → ``{"mtime_ns", "bytes"}``。

    复杂度:
        时间 O(缓存条目数),空间同。
    """
    global _disk_cache
    if _disk_cache is not None:
        return _disk_cache
    loaded: dict[str, dict] = {}
    path = _disk_cache_path()
    if path is not None:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            entries = document.get("dirs")
            if isinstance(entries, dict):
                for key, item in entries.items():
                    if not isinstance(item, dict):
                        continue
                    mtime_ns = item.get("mtime_ns")
                    size = item.get("bytes")
                    if not isinstance(mtime_ns, int) or not isinstance(size, int):
                        continue
                    if not Path(key).is_dir():
                        continue
                    loaded[key] = {"mtime_ns": mtime_ns, "bytes": size}
        except (OSError, ValueError, TypeError, AttributeError):
            loaded = {}
    _disk_cache = loaded
    return _disk_cache


def _save_disk_cache() -> None:
    """把磁盘缓存写回(先写临时文件再替换);失败静默忽略。

    这是**加速缓存**,写不进去只影响下次启动的首个请求耗时,不影响统计正确性。
    """
    if _disk_cache is None:
        return
    path = _disk_cache_path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            path,
            json.dumps({"schema": 1, "dirs": _disk_cache}, ensure_ascii=False),
            fsync=False,
        )
    except (OSError, ValueError):
        return


def _scan_unique_bytes(directory: Path) -> int:
    """遍历目录树,按 inode 汇总唯一字节数。

    目录项只用来区分文件与子目录;大小与 inode 必须走 ``os.stat``:Windows 上
    ``DirEntry.stat(...)`` 给的是 ``FindFirstFile`` 的属性缓存,``st_ino`` 为 0,
    按它去重会把所有文件并成一个 inode。

    Args:
        directory: 起始目录。

    Returns:
        int: 去重后的字节合计。

    复杂度:
        时间 O(文件数 + 目录数),空间 O(唯一 inode 数)。
    """
    inodes: dict[tuple[int, int], int] = {}
    stack = [str(directory)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        file_stat = os.stat(entry.path)
                    except OSError:
                        continue
                    # 没有可用 inode 的文件系统:退回按路径计,不做去重。
                    if file_stat.st_ino:
                        key = (file_stat.st_dev, file_stat.st_ino)
                    else:
                        key = (0, hash(entry.path))
                    inodes.setdefault(key, file_stat.st_size)
        except OSError:
            continue
    return sum(inodes.values())


def unique_tree_bytes(directory: Path) -> int:
    """目录树内文件的**唯一**字节数(硬链接按 inode 去重)。

    缓存键是目录自身的 mtime:发布新索引会更新游戏目录的 mtime,
    由此失效重算;常态请求命中内存或磁盘缓存,零成本。
    Args:
        directory: 游戏目录(旧布局为 ``generations/<game>``)。

    Returns:
        int: 去重后的字节合计;目录缺失或不可读为 0。

    复杂度:
        时间 O(文件数)(仅目录 mtime 变化后一次),空间 O(唯一 inode 数)。
    """
    try:
        stat = directory.stat()
    except OSError:
        return 0
    if not directory.is_dir():
        return 0
    key = str(directory)
    mtime_ns = stat.st_mtime_ns
    cached = _unique_cache.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    with _scan_lock:
        # 等锁期间别的线程(启动预热 / 并发请求)可能已经算完。
        cached = _unique_cache.get(key)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        disk = _load_disk_cache().get(key)
        if disk is not None and disk["mtime_ns"] == mtime_ns:
            total = int(disk["bytes"])
        else:
            total = _scan_unique_bytes(directory)
            _load_disk_cache()[key] = {"mtime_ns": mtime_ns, "bytes": total}
            _save_disk_cache()
        _unique_cache[key] = (mtime_ns, total)
        return total


def forget(library_root: str | os.PathLike[str], game: str) -> int:
    """丢掉某个游戏的统计缓存(内存 + 磁盘),返回清掉的条目数。

    卸载后主动调用。正确性本来不依赖它(缓存键带路径与指纹,目录没了自然
    重算),留着这些条目只会让下次落盘多写一堆指向已删路径的垃圾。

    Args:
        library_root: 库根目录(与 :func:`build_stats` 传入的同一个,否则前缀对不上)。
        game: 游戏 id。

    Returns:
        int: 从内存与磁盘缓存里清掉的条目总数。

    复杂度:
        时间 O(缓存条目数),空间 O(1)。
    """
    root = Path(library_root)
    prefixes = (
        str(root / game),
        str(root / "generations" / game),
        str(root / "derived" / game),
    )

    def belongs_to_game(key: str) -> bool:
        """按路径段边界匹配缓存键，避免误删前缀相同的其他游戏。"""
        return any(
            key == prefix or key.startswith(prefix.rstrip("\\/") + os.sep)
            for prefix in prefixes
        )

    removed = 0
    for cache in (_unique_cache, _index_cache):
        for key in [key for key in cache if belongs_to_game(key)]:
            del cache[key]
            removed += 1
    disk = _load_disk_cache()
    for key in [key for key in disk if belongs_to_game(key)]:
        del disk[key]
        removed += 1
    if removed:
        _save_disk_cache()
    return removed


def prewarm(library_root: str | os.PathLike[str]) -> None:
    """在后台线程里先算一遍主页统计,让首个 ``/stats.json`` 请求命中缓存。

    只用于启动预热;任何异常都吞掉——预热失败时请求路径会自己重算。
    """
    try:
        manifest = json.loads((Path(library_root) / "manifest.json").read_text(encoding="utf-8"))
        games = [
            {"id": item.get("id", ""), "name": item.get("name", "")}
            for item in manifest.get("games") or []
            if isinstance(item, dict)
        ]
    except (OSError, ValueError, AttributeError):
        return
    try:
        build_stats(library_root, games)
    except Exception:
        return


def _index_stats(index_path: Path) -> dict | None:
    """读取 index 统计;同一代际并发请求只解析一次。

    Args:
        index_path: 激活索引路径。

    Returns:
        dict | None: 统计文档;索引读不出时为 ``None``。

    复杂度:
        时间 O(index 大小)(仅 mtime 变化后一次),空间 O(kind 数 + 样例上限)。
    """
    try:
        stat = index_path.stat()
    except OSError:
        return None
    key = str(index_path)
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    cached = _index_cache.get(key)
    if cached is not None and cached[:2] == fingerprint:
        return cached[2]
    with _index_lock:
        # 等锁期间预热线程可能已经解析完,再查一次避免重复读整份索引。
        cached = _index_cache.get(key)
        if cached is not None and cached[:2] == fingerprint:
            return cached[2]
        return _parse_index_stats(index_path)


def _parse_index_stats(index_path: Path) -> dict | None:
    """解析一个代际 index,产出统计与完整性;失败为 ``None``(卡片回退占位)。

    ``complete`` 表示代际里没有可导出条目缺文件:条目非空,且扣掉
    :data:`METADATA_EXTENSIONS` 的编辑期数据后不再有缺口。缺 ``complete``
    字段的条目按不完整处理(fail-closed:宁可多报缺口,也不把不确定当完整)。

    Returns:
        dict | None: 统计文档。``kindProgress`` 为按字母序排列的
        ``{kind: {"total", "done"}}``:``total`` 是该 kind 的条目数
        (结构不符的非字典条目计入 ``"other"``),``done`` 为 ``total`` 减去
        该 kind 的缺口数。metadata 条目按完成计,与 ``complete`` 同口径。
        空代际为 ``{}``;索引读不出时返回 ``None``。

    复杂度:
        时间 O(index 大小)(仅 mtime 变化后一次),空间 O(kind 数 + 样例上限)。
    """
    try:
        stat = index_path.stat()
    except OSError:
        return None
    key = str(index_path)
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    cached = _index_cache.get(key)
    if cached is not None and cached[:2] == fingerprint:
        return cached[2]
    try:
        document = json.loads(index_path.read_text(encoding="utf-8"))
        entries = document["entries"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    # 索引结构不符不是"零缺口",而是读不出统计:返回 None 让卡片回退占位。
    if not isinstance(entries, list):
        return None
    kinds: dict[str, int] = {}
    files = 0
    exported_files: set[tuple[str, str]] = set()
    for entry in entries:
        if isinstance(entry, dict) and _has_files(entry):
            exported_files.add((_entry_extension(entry), _entry_directory(entry)))
    gaps = 0
    gap_kinds: dict[str, int] = {}
    metadata = 0
    metadata_kinds: dict[str, int] = {}
    samples: list[dict] = []
    # 结构不符的条目没有 kind,但缺口记在 "other";total 也要对得上,否则 done 会为负。
    non_dict_entries = 0
    for entry in entries:
        if not isinstance(entry, dict):
            # 结构不符的条目无法判定完整性:计入缺口但不猜 kind。
            gaps += 1
            gap_kinds["other"] = gap_kinds.get("other", 0) + 1
            non_dict_entries += 1
            continue
        kind = str(entry.get("kind") or "other")
        kinds[kind] = kinds.get(kind, 0) + 1
        for item in entry.get("files") or []:
            if isinstance(item, dict):
                files += 1
        if entry.get("complete") is True:
            continue
        if _is_metadata_entry(entry, exported_files):
            metadata += 1
            metadata_kinds[kind] = metadata_kinds.get(kind, 0) + 1
            continue
        gaps += 1
        gap_kinds[kind] = gap_kinds.get(kind, 0) + 1
        if len(samples) < GAP_SAMPLE_LIMIT:
            samples.append(
                {
                    "key": str(entry.get("key") or ""),
                    "kind": kind,
                    "reason": _gap_reason(entry),
                }
            )
    # 按 kind 的完成度:total 与 kinds 同源,非字典条目并入 "other";done 只扣
    # 真缺口(metadata 已在上面的循环里跳过),与布尔 complete 同口径。键排序保稳定。
    totals = dict(kinds)
    if non_dict_entries:
        totals["other"] = totals.get("other", 0) + non_dict_entries
    kind_progress = {
        kind: {"total": total, "done": max(0, total - gap_kinds.get(kind, 0))}
        for kind, total in sorted(totals.items())
    }
    stats = {
        "generation": str(document.get("generation") or ""),
        "kinds": kinds,
        "kindProgress": kind_progress,
        "files": files,
        "entries": len(entries),
        # 空索引不算完整可用(与 activate 同一判断,``all([])`` 恒真的坑不再复现)。
        "complete": len(entries) > 0 and gaps == 0,
        "gaps": {
            "count": gaps,
            "kinds": gap_kinds,
            "samples": samples,
            "truncated": gaps > len(samples),
        },
        # 设计上不导出的编辑期数据:数量单独报,不与可播内容缺口混在一起。
        "metadata": {
            "count": metadata,
            "kinds": metadata_kinds,
        },
        # bytes 由调用方按唯一占用回填,这里不预填。
        "bytes": 0,
        "updatedAt": _mtime_date(index_path),
    }
    _index_cache[key] = (fingerprint[0], fingerprint[1], stats)
    return stats


def _mtime_date(path: Path) -> str:
    """index 的修改日期(``YYYY-MM-DD``,本地时区;主页「更新于」用)。"""
    try:
        import datetime

        return datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return ""


def build_stats(library_root: str | os.PathLike[str], games: list[dict]) -> dict:
    """构造 ``/stats.json`` 文档。

    Args:
        library_root: 库根目录。
        games: ``registry`` 的游戏列表(``{"id","name",...}``)。

    Returns:
        dict: ``{"schema", "games": [{"id","name","generation","kinds",
        "kindProgress","files","entries","complete","gaps","metadata","bytes",
        "updatedAt","available","installed"}]}``;``installed=false`` 表示清单里
        没有该游戏(**未安装**);装了但索引读不出时 ``installed=true`` 而
        ``available=false`` —— 那是**损坏**,不是没装,界面上必须能区分。没有
        可用代际时 ``complete=null``(未知),统计字段为零值。``kindProgress``
        为 ``{kind: {"total","done"}}``(键按字母序),``total`` 是该 kind 的条目
        数,``done`` 已扣除该 kind 的缺口;不可用或空代际时为 ``{}``。``gaps``
        为 ``{"count","kinds","samples","truncated"}``;``metadata`` 为
        ``{"count","kinds"}``,是设计上不导出、不计入缺口的编辑期数据。

    复杂度:
        时间 O(游戏数 + 激活 index 大小)(命中缓存时只 O(游戏数)),空间 O(游戏数)。
    """
    root = Path(library_root).resolve()
    try:
        current = read_manifest(root)
    except (OSError, ValueError, TypeError, AttributeError, IncompatibleLibrary):
        current = None
    installed_games = current.games if current is not None else []
    result = []
    for game in games:
        entry = {
            "id": game.get("id", ""),
            "name": game.get("name", ""),
            "generation": "",
            "kinds": {},
            "kindProgress": {},
            "files": 0,
            "entries": 0,
            # 没有可用索引时完整性是**未知**而不是"完整":缺字段用 null 表达。
            "complete": None,
            "gaps": {"count": 0, "kinds": {}, "samples": [], "truncated": False},
            "metadata": {"count": 0, "kinds": {}},
            "bytes": 0,
            "updatedAt": "",
            "available": False,
            # 未安装 ≠ 装了但读不出:前者是正常状态,后者是损坏。
            "installed": False,
        }
        try:
            game_id = str(game.get("id", ""))
            installed = next(item for item in installed_games if item.id == game_id)
            entry["installed"] = True
            generation = str(installed.generation or "")
            index_path = active_index_path(root, game_id, manifest=current)
            stats = _index_stats(index_path) if generation else None
            active_root = active_game_root(root, game_id, manifest=current)
            legacy_root = root / "generations" / game_id / generation
            size_root = (
                root / "generations" / game_id
                if not installed.index and active_root == legacy_root
                else active_root
            )
        except (AttributeError, OSError, ValueError, StopIteration):
            stats = None
            size_root = None
        if stats is not None:
            entry.update(stats)
            entry["available"] = True
            # 新布局只统计游戏活树；旧布局继续统计该游戏的代际总目录。
            entry["bytes"] = unique_tree_bytes(size_root) if size_root is not None else 0
        result.append(entry)
    return {"schema": SCHEMA, "games": result}
