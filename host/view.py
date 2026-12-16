"""观看层分片清单:``GET /api/games/<game>/view``。

三个页面(播放页、游戏页、两个独立页)以前各自拼库路径、各自判断"有没有拆分
索引、还是不是当前代"。口径分散的后果是每加一个页面就重写一遍,而且很容易写出
"拿旧分片当新代际"的错。这里把它收成**一个端点**:输入游戏 id,输出这一代该读
哪些文件,以及拿不到分片时该退回哪份完整索引。

端点只报**库内相对路径**(``<game>/view/chara.json``),不拼
``/lib`` 前缀:客户端本来就从 ``/config.json`` 拿到了 ``libraryRoot``,再在服务端
硬编码一份前缀就成了两处唯一来源。

文档形状::

    {
      "schema": 1, "game": "tskx", "generation": "g0051",
      "source": "split",                     // split = 有分片;full = 退回完整索引
      "path": "derived/tskx",
      "indexPath": "derived/tskx/index.json",
      "counts": {"entries": 140792, "kinds": {"chara": 12000, ...}},
      "shards": [{"kind": "chara", "path": ".../view/chara.json", "entries": 12000},
                 {"kind": "voice", "path": ".../view/voice-a014.json", "entries": 120,
                  "selector": "a014"}],
      // 仅 ?entryState=1 且在分片有效时附加;取自完整索引,按代际缓存。
      "sourceIdentity": {"asset_version": "...", "catalog_hash": "..."},
      "incomplete": ["<不完整的条目 key>", ...]
    }

``source=full`` 时 ``shards`` 为空:更早的采集版本没有 ``view/``,
观看层照旧读完整索引,不因为没升级就白屏。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.library import view_index
from core.library.layout import active_game_root
from core.library.manifest import read_manifest

#: 清单文档格式版本(与 :mod:`core.library.view_index` 的分片版本独立演进)。
SCHEMA = 1


#: 条目状态缓存上限:库清单每代换一次,只留最近几个代际的解析结果。
_ENTRY_STATE_CACHE_MAX = 4
#: 条目状态缓存:``(索引路径, mtime_ns, 大小)`` -> ``{"source", "incomplete"}``。
#: 只存来源与不完整键,不保留整份索引;解析时的临时内存随函数返回释放。
_ENTRY_STATE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
#: 不完整条目超过这个数就不下发:上千条键的列表会让清单失去「比完整索引小」的意义。
_ENTRY_STATE_INCOMPLETE_MAX = 20000


class ViewNotFound(LookupError):
    """该游戏没有可用版本(未安装、清单里没条目、游戏树不存在)。"""


def _entry_state(root: Path, row: Any) -> dict[str, Any] | None:
    """从激活代际索引里取来源身份与不完整条目键。

    观看层分片只带文件路径,不带 ``source`` 与 ``complete``;DOTABYSS 一类页面
    需要它们判断派生文档身份和批量下载状态。这里按需读取一次完整索引,按
    「路径 + mtime + 大小」缓存,同一代际后续请求不再解析。

    Args:
        root: 库根目录。
        row: 清单里的游戏条目(带 ``index``)。

    Returns:
        dict | None: ``{"source": {...}, "incomplete": [...]}``;索引缺失、
        写坏、来源不全或不完整条目过多时返回 ``None``(调用方不带这些字段,
        观看层据此退回完整索引)。
    """
    relative = getattr(row, "index", None)
    if not relative:
        return None
    path = root / relative
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    hit = _ENTRY_STATE_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        with path.open(encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    source = doc.get("source")
    entries = doc.get("entries")
    if not isinstance(source, dict) or not isinstance(entries, list):
        return None
    asset_version = source.get("asset_version")
    catalog_hash = source.get("catalog_hash")
    if not isinstance(asset_version, str) or not asset_version:
        return None
    if not isinstance(catalog_hash, str) or not catalog_hash:
        return None
    incomplete = [
        entry["key"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("key"), str)
        and entry.get("complete") is not True
    ]
    if len(incomplete) > _ENTRY_STATE_INCOMPLETE_MAX:
        return None
    result = {
        "source": {"asset_version": asset_version, "catalog_hash": catalog_hash},
        "incomplete": incomplete,
    }
    if len(_ENTRY_STATE_CACHE) >= _ENTRY_STATE_CACHE_MAX:
        _ENTRY_STATE_CACHE.pop(next(iter(_ENTRY_STATE_CACHE)))
    _ENTRY_STATE_CACHE[key] = result
    return result


def _game_row(library_root: Path, game: str) -> Any:
    """从库清单里取该游戏的激活条目。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        object: 带 ``generation`` / ``path`` 的清单条目。

    Raises:
        ViewNotFound: 清单缺失、没有该游戏、或条目缺 ``generation``/``path``。

    复杂度:
        时间 O(清单大小),空间 O(游戏数)。
    """
    current = read_manifest(library_root)
    row = next((item for item in (current.games if current else []) if item.id == game), None)
    if row is None:
        raise ViewNotFound(f"清单里没有游戏 {game}(未安装)")
    if not row.generation or not row.path:
        raise ViewNotFound(f"清单里 {game} 的条目缺 generation/path")
    return row


def _relative(root: Path, path: Path) -> str:
    """库内相对 POSIX 路径(用于交给客户端拼 URL)。

    Args:
        root: 库根目录。
        path: 库内绝对路径。

    Returns:
        str: 形如 ``tskx/view/chara.json``。

    Raises:
        ViewNotFound: ``path`` 不在 ``root`` 之下(清单被改坏时不外泄绝对路径)。

    复杂度:
        时间 O(路径长度),空间同阶。
    """
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:
        raise ViewNotFound("当前游戏目录不在资源库内") from exc


def view_manifest(library_root: str | Path, game: str, *, entry_state: bool = False) -> dict:
    """生成某游戏当前代际的观看层分片清单。

    Args:
        library_root: 库根目录。
        game: 游戏 id(调用方已校验过是注册游戏)。
        entry_state: 有分片时是否附带 ``source`` 与 ``incomplete``。读取需要
            解析一次完整索引,按代际缓存;不请求的调用方(例如 TSKX 的
            上百 MB 索引)不付这份代价。

    Returns:
        dict: 见模块说明的文档形状;``source`` 为 ``"split"`` 或 ``"full"``。

    Raises:
        ViewNotFound: 该游戏未安装,或游戏树不存在。
        OSError: 清单/分片清单存在但读不出来(权限等)。

    复杂度:
        时间 O(清单大小 + 分片清单大小),空间 O(分片数)。
    """
    root = Path(library_root)
    row = _game_row(root, game)
    try:
        game_tree = active_game_root(root, game)
    except (OSError, ValueError) as exc:
        raise ViewNotFound(f"游戏 {game} 的资源目录不存在") from exc

    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "game": game,
        "generation": row.generation,
        "path": f"derived/{game}",
        "indexPath": f"derived/{game}/index.json",
    }

    manifest = view_index.read_shard_manifest(game_tree / view_index.VIEW_DIR)
    # 分片必须属于**这一版**:清单里写着别的代际,说明游戏树被替换过或分片是旧的,
    # 按其代际号读会张冠李戴,直接退回完整索引。
    if manifest is None or manifest.get("game") != game or manifest.get("generation") != row.generation:
        counts = row.entry_count if isinstance(row.entry_count, int) and row.entry_count >= 0 else 0
        return {
            **doc,
            "source": "full",
            "counts": {"entries": counts, "kinds": {}},
            "shards": [],
        }

    shards = view_index.shard_files(manifest)
    kinds: dict[str, int] = {}
    for shard in shards:
        kinds[shard["kind"]] = kinds.get(shard["kind"], 0) + shard["entries"]
    public = []
    for shard in shards:
        declaration = {
            "kind": shard["kind"],
            "path": f"derived/{game}/view/{shard['file']}",
            "entries": shard["entries"],
        }
        if "selector" in shard:
            declaration["selector"] = shard["selector"]
        public.append(declaration)
    result: dict[str, Any] = {
        **doc,
        "source": "split",
        "counts": {
            "entries": view_index.total_entries(manifest, shards),
            "kinds": kinds,
        },
        "shards": public,
    }
    if entry_state:
        state = _entry_state(root, row)
        if state is not None:
            result["sourceIdentity"] = state["source"]
            result["incomplete"] = state["incomplete"]
    return result
