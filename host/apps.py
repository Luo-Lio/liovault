"""应用列表与安装前空间预检。

**用途**:首页「添加」以前只在前端插一张卡,没有真实的安装入口。这里把
「库里有哪些游戏、装没装、大约要多少空间、现在装得了装不了」收成一份只读文档,
再给一个会做预检的安装动作;真正的下载仍走 :mod:`collector.tasks` 的既有任务
队列,不另建一套。

体积估算的数据来源按可靠性排序,取得到就用,取不到就明说未知:

1. ``download-index``:本机下载清单(``data/index/<game>/<game>.download.json``)
   里全部 bundle 都带非零 ``bytes`` 时,按 bundle 名去重求和;
2. ``cache``:清单缺尺寸(星骑士的清单就是 ``bytes: 0``)且缓存覆盖全部 bundle
   时,量一遍缓存目录的实际占用;
3. ``unknown``:清单存在但缓存不完整,或两样都没有(`estimateBytes` 为 ``null``),
   界面显示「体积未知」,预检不拦。

预检要求的空间按来源区分:``cache`` 说明包已经在本机,安装只是再写一份活树,
所以要 ``估算 + 余量``;``download-index`` 还要额外下载,按 ``2 × 估算 + 余量``。
这是估算口径,解包后的压缩比差异不在计算内,界面上写「约」。

安装范围固定在「全部内容 + general 层 + HighQuality + 不限条数」:验收
是「从零添加一个游戏」;更新、按章节挑选、成人层开关不在首次安装范围内。首次安装提交
``action="install"``,任务自己刷新官方下载清单,所以列表不再要求本机预置清单。
DOTABYSS 这类要求首次采集全范围的模块,按它自己的 `require_full_initial_scope`
放开质量层与资源层,否则任务只会在后台失败。
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from collector import paths
from collector.tasks import TaskBlocked, TaskState
from collector.wizard import validate_payload
from core.module import optional_capability
from core.registry import load_game_modules
from host.registry import build_registry

if TYPE_CHECKING:
    from core.plugins import PluginManager

#: 预检额外要求的余量:清单、临时文件与写放大都不大,512 MiB 足够挡明显不够的盘。
HEADROOM_BYTES = 512 * 1024 * 1024

#: 估算的进程内记忆:键是来源路径,值是 (指纹, 字节数)。目录指纹用 mtime,
#: 清单指纹用 (mtime, size);指纹一致就不重复遍历或解析。
_estimate_cache: dict[str, tuple[object, object]] = {}


class InstallRefused(RuntimeError):
    """安装请求被拒绝(带 HTTP 状态码,由服务层原样转成 API 错误)。

    Attributes:
        status: 建议返回的 HTTP 状态码(400/409/507)。
    """

    def __init__(self, status: int, message: str) -> None:
        """保存状态码与人类可读的原因。

        Args:
            status: HTTP 状态码。
            message: 给界面看的中文原因。

        复杂度:
            时间/空间 O(1)。
        """
        super().__init__(message)
        self.status = int(status)


def _dir_bytes(root: Path) -> int:
    """递归统计目录内普通文件的总字节数(不跟随目录链接,硬链接只算一次)。

    缓存目录里常见同一份包被硬链接到别处;按路径逐个相加会把同一份字节算两遍,
    估算因此偏大。``st_nlink > 1`` 的文件按 ``(st_dev, st_ino)`` 去重,其余文件
    直接累加,不改变普通目录的读数。

    Args:
        root: 待统计目录;不存在或不可读时按 0 处理 —— 估算不该让列表接口失败。

    Returns:
        int: 总字节数(非负)。

    复杂度:
        时间 O(文件数),空间 O(硬链接文件数 + 目录深度)。
    """
    total = 0
    seen: set[tuple[int, int]] = set()
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                info = (Path(dirpath) / name).stat()
            except OSError:
                # 单个文件读不到(被占用/权限)不该让整份估算失败,跳过即可。
                continue
            if info.st_nlink > 1:
                # 同一 inode 的多个目录项只是一份数据;首次计入,其余跳过。
                key = (info.st_dev, info.st_ino)
                if key in seen:
                    continue
                seen.add(key)
            total += info.st_size
    return total


def _download_index_estimate(game: str) -> tuple[int | None, frozenset[str] | None]:
    """从下载清单按 bundle 名去重估算下载体积。

    清单最大的那份有上百 MB、数十万条,解析一次要秒级;按路径的
    ``(mtime, size)`` 记忆,列表反复打开时不重复解析。

    Args:
        game: 游戏 id。

    Returns:
        tuple[int | None, frozenset[str] | None]: 总字节数与清单中的 bundle 名。
        清单缺失或结构不符时两项都为 ``None``;有 bundle 名但缺尺寸时只有第一项
        为 ``None``。

    复杂度:
        时间 O(首次解析的条目数;命中记忆后 O(1)),空间 O(bundle 数)。
    """
    path = paths.default_index_path(game)
    try:
        info = path.stat()
    except OSError:
        return None, None
    key = "index:" + str(path)
    hit = _estimate_cache.get(key)
    if hit is not None and hit[0] == (info.st_mtime, info.st_size):
        return cast(tuple[int | None, frozenset[str] | None], hit[1])
    estimate = _sum_index_bytes(path)
    _estimate_cache[key] = ((info.st_mtime, info.st_size), estimate)
    return estimate


def _sum_index_bytes(path: Path) -> tuple[int | None, frozenset[str] | None]:
    """解析下载清单,返回去重 bundle 名与可用的总字节数。

    Args:
        path: 下载清单路径。

    Returns:
        tuple[int | None, frozenset[str] | None]: 去重后的 bundle 总字节数和名称。
        清单存在但缺尺寸时保留名称,以便判断缓存是否完整。

    复杂度:
        时间 O(清单大小),空间 O(bundle 数)。
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None, None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None, None
    if not isinstance(doc, dict):
        return None, None
    sizes: dict[str, int] = {}
    bundle_names: set[str] = set()
    entries = doc.get("entries")
    if not isinstance(entries, list):
        return None, None
    for entry in entries:
        if not isinstance(entry, Mapping):
            return None, None
        refs = entry.get("bundle_refs")
        if not isinstance(refs, list):
            return None, None
        for ref in refs:
            if not isinstance(ref, Mapping):
                return None, None
            name = ref.get("name")
            size = ref.get("bytes")
            if not isinstance(name, str) or not name:
                return None, None
            bundle_names.add(name)
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                # 清单还没量过尺寸:整份不可用于下载体积估算,但名称仍可检查缓存完整性。
                continue
            sizes[name] = size
    if not bundle_names:
        return None, None
    total = None if bundle_names.difference(sizes) else sum(sizes.values())
    return total, frozenset(bundle_names)


def _cache_file_names(root: Path) -> frozenset[str]:
    """返回缓存树中的文件名,排除旁挂的 ``.meta`` 文件。"""
    names: set[str] = set()
    for _dirpath, _dirnames, filenames in os.walk(root):
        names.update(name for name in filenames if not name.endswith(".meta"))
    return frozenset(names)


def _cache_estimate(game: str, bundle_names: frozenset[str] | None = None) -> int | None:
    """量一遍 bundle 缓存的实际占用,作为下载体积的替代估算。

    缓存布局按游戏不同:多数游戏把包放在 ``cache/<game>/bundle``,Aoharu 的取回
    工具则写到 ``cache/<game>/library-appv110``。先量标准 bundle 目录,为空时再量
    该游戏的缓存根 —— 两种布局都按「本机已有包」的口径给估算,不猜远端尺寸。

    Args:
        game: 游戏 id。
        bundle_names: 下载清单中的 bundle 名;传入时缓存必须覆盖这些名称,否则不返回
            部分缓存的体积。

    Returns:
        int | None: 缓存总字节数;清单存在但缓存未覆盖全部 bundle 时返回 ``None``。

    复杂度:
        时间 O(首次遍历的文件数;命中记忆后 O(1)),空间 O(1)。
    """
    bundle_dir = paths.default_cache_dir(game)
    candidates = [bundle_dir, bundle_dir.parent]
    for root in candidates:
        try:
            stamp = root.stat().st_mtime
        except OSError:
            continue
        key = str(root)
        hit = _estimate_cache.get(key)
        if hit is not None and hit[0] == stamp:
            total, cached_names = cast(tuple[int, frozenset[str]], hit[1])
        else:
            total = _dir_bytes(root)
            cached_names = _cache_file_names(root)
            _estimate_cache[key] = (stamp, (total, cached_names))
        if total:
            if bundle_names is not None and not bundle_names.issubset(cached_names):
                continue
            return total
    return None


def estimate_install(game: str) -> tuple[int | None, str]:
    """估算一次全新安装需要下载多少字节。

    Args:
        game: 游戏 id。

    Returns:
        tuple[int | None, str]: ``(字节数或 None, 来源)``;来源是
        ``"download-index"`` / ``"cache"`` / ``"unknown"``。

    复杂度:
        与所用的估算来源相同。
    """
    size, bundle_names = _download_index_estimate(game)
    if size is not None:
        return size, "download-index"
    size = _cache_estimate(game, bundle_names)
    if size is not None:
        return size, "cache"
    return None, "unknown"


def free_bytes(path: str | Path) -> int:
    """取目标路径所在磁盘的可用空间。

    Args:
        path: 库根或任意目标路径;路径不存在时向上找第一个存在的父目录。

    Returns:
        int: 可用字节数;一路都找不到可访问目录时返回 0(预检按不足处理)。

    复杂度:
        时间 O(路径深度),空间 O(1)。
    """
    current = Path(path)
    while True:
        try:
            return int(shutil.disk_usage(current).free)
        except OSError:
            parent = current.parent
            if parent == current:
                return 0
            current = parent


def required_bytes(app: Mapping[str, Any]) -> int | None:
    """按估算来源算安装前要求的可用空间。

    Args:
        app: :func:`list_apps` 里的一项(读 ``estimateBytes`` 与 ``estimateSource``)。

    Returns:
        int | None: 要求字节数;体积未知时返回 ``None``(不拦截)。

    复杂度:
        时间/空间 O(1)。
    """
    size = app.get("estimateBytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        return None
    source = app.get("estimateSource")
    copies = 2 if source == "download-index" else 1
    return size * copies + HEADROOM_BYTES


def _format_gib(value: int) -> str:
    """把字节格式化成一位小数的 GB(与观看层其它体积显示同一口径:1024 进制)。

    Args:
        value: 字节数。

    Returns:
        str: 形如 ``"21.8 GB"``。

    复杂度:
        时间/空间 O(1)。
    """
    return f"{value / (1024 ** 3):.1f} GB"


def check_space(app: Mapping[str, Any], free: int) -> None:
    """空间不足时抛 :class:`InstallRefused`(507),否则返回。

    Args:
        app: 应用列表里的一项。
        free: 当前可用字节数。

    Raises:
        InstallRefused: 估算已知且可用空间小于要求时(507)。

    复杂度:
        时间/空间 O(1)。
    """
    need = required_bytes(app)
    if need is None:
        return
    if free < need:
        raise InstallRefused(
            507,
            f"空间不足:需要约 {_format_gib(need)},当前可用 {_format_gib(free)}",
        )


def list_apps(
    library_root: str | Path,
    games_root: str | Path,
    *,
    plugins: PluginManager | None = None,
) -> dict[str, Any]:
    """构造 ``GET /api/apps`` 的响应文档。

    Args:
        library_root: 库根目录(读 manifest 与可用空间)。
        games_root: 游戏注册目录(``games/``)。
        plugins: 可选的插件管理器;生效插件覆盖同 id 的展示声明。

    Returns:
        dict: ``{"apps": [...], "freeBytes": int, "libraryRoot": str}``;每项含
        ``id`` / ``name`` / ``installed`` / ``generation`` / ``entries`` /
        ``complete`` / ``estimateBytes`` / ``estimateSource`` / ``installable`` /
        ``installableReason`` / ``metadata``。未安装或只有目录快照时中间四项为
        ``None``;体积估算只对**未安装**的游戏计算(列表请求不遍历已装库的缓存)。
        所有未安装游戏都可从列表安装,下载清单按需在安装任务中刷新。
        ``metadata=true`` 表示该游戏只有插件发布时的目录快照,素材还没下载;
        应用列表把它按「未安装」处理,但游戏页仍可打开查看目录。
        ``complete`` 原样取 ``manifest.json`` 的发布快照(要求每个条目 ``complete``);
        界面用的「没有可导出缺口」以 `/stats.json` 为准,两者对含编辑期数据
        (``.mat`` 等)的代际会不同,应用列表不拿它判断能否打开。

    复杂度:
        时间 O(游戏数 × 估算成本),空间 O(游戏数)。
    """
    library_root = Path(library_root)
    games_root = Path(games_root)
    registry = build_registry(games_root, library_root, plugins=plugins)
    installed = registry.get("installed")
    if not isinstance(installed, Mapping):
        installed = {}
    apps: list[dict[str, Any]] = []
    for game in registry.get("games") or []:
        if not isinstance(game, Mapping):
            continue
        game_id = game.get("id")
        if not isinstance(game_id, str) or not game_id:
            continue
        pointer = installed.get(game_id)
        pointer = pointer if isinstance(pointer, Mapping) else None
        metadata = pointer is not None and pointer.get("metadata") is True
        installed_now = pointer is not None and not metadata
        # 体积估算只服务「还没装、准备装」的场景:已安装的游戏不必为一次列表请求
        # 遍历上万个包文件(星骑士缓存约 2 万文件、2 秒),列表也就不会随库变大而变慢。
        estimate, source = (None, "unknown") if installed_now else estimate_install(game_id)
        installable = not installed_now
        installable_reason = None
        item = {
            "id": game_id,
            "name": game.get("name") if isinstance(game.get("name"), str) else game_id,
            "installed": installed_now,
            "metadata": metadata,
            "generation": pointer.get("generation") if pointer else None,
            "entries": pointer.get("entry_count") if pointer else None,
            "complete": pointer.get("complete") if pointer else None,
            "estimateBytes": estimate,
            "estimateSource": source,
            "installable": installable,
            "installableReason": installable_reason,
        }
        if isinstance(game.get("gameError"), str):
            item["error"] = game["gameError"]
        apps.append(item)
    return {
        "apps": apps,
        "freeBytes": free_bytes(library_root),
        "libraryRoot": str(library_root.resolve()),
    }


def install_payload(game: str, module: Any | None = None) -> dict[str, Any]:
    """构造「全新安装」的任务参数(范围见模块 docstring)。

    DOTABYSS 这类严格模块要求首次采集就是全范围(`require_full_initial_scope`),
    只给 HighQuality / general 会让任务在后台直接失败;这种模块按它自己的要求
    放开质量层与资源层,其余游戏仍用安装范围约定。

    Args:
        game: 游戏 id。
        module: 可选的游戏模块;``None`` 表示按缺省范围(HighQuality / general)。

    Returns:
        dict: 任务 payload;``limit=0`` 表示不限条数,缺省键由
        :func:`collector.wizard.validate_payload` 补齐。

    复杂度:
        时间/空间 O(1)。
    """
    payload: dict[str, Any] = {
        "game": game,
        "action": "install",
        "limit": 0,
        "allow_version_change": True,
    }
    if optional_capability(module, "require_full_initial_scope") is True:
        payload["quality"] = "all"
        payload["layer"] = "all"
    return payload


def _game_module(
    games_root: str | Path,
    game: str,
    plugins: PluginManager | None = None,
) -> Any | None:
    """取游戏模块;模块载入失败时返回 ``None``(安装范围退回缺省)。

    Args:
        games_root: 游戏注册目录。
        game: 游戏 id。
        plugins: 可选的插件管理器。

    Returns:
        Any | None: 模块对象或 ``None``。

    复杂度:
        时间 O(游戏数 + 模块导入),空间 O(游戏数)。
    """
    try:
        if plugins is None:
            modules = load_game_modules(Path(games_root))
        else:
            modules = load_game_modules(Path(games_root), plugins=plugins)
        return modules.get(game)
    except (OSError, ValueError, KeyError, ImportError, TypeError, AttributeError):
        # 模块坏了会在采集阶段报出真实原因;这里只负责决定安装范围,不抢错误。
        return None


def start_install(host: Any, game: str) -> str:
    """预检通过后启动一次安装任务,返回任务 id。

    Args:
        host: :class:`host.server.LibraryHost`(读库根、游戏根、任务管理器与白名单)。
        game: 游戏 id。

    Returns:
        str: 新任务 id。

    Raises:
        InstallRefused: 400(未注册)、409(已安装或已有任务)、507(空间不足)。

    复杂度:
        时间 O(游戏数 × 估算成本 + 活任务数),空间 O(1)。
    """
    if game not in host.allowed_games:
        raise InstallRefused(400, "未注册游戏")
    plugins = getattr(host, "plugins", None)
    doc = list_apps(host.library_root, host.games_root, plugins=plugins)
    app = next((item for item in doc["apps"] if item.get("id") == game), None)
    if app is None:
        raise InstallRefused(400, "未注册游戏")
    if app.get("installed"):
        # 已安装的重新采集属于更新;这里拦住,避免把「添加」当成
        # 隐形的全量重采入口。
        raise InstallRefused(409, "该游戏已安装;重新采集请等更新功能")
    if app.get("installable") is False:
        raise InstallRefused(409, str(app.get("installableReason") or "该游戏暂时不能从应用列表安装"))
    if host.tasks is None:
        raise InstallRefused(503, "本实例未装配任务队列")
    for record in host.tasks.list():
        if record.game == game and record.state in (TaskState.PENDING, TaskState.RUNNING):
            raise InstallRefused(409, "该游戏已有采集任务在跑")
    check_space(app, int(doc["freeBytes"]))
    try:
        payload = install_payload(
            game,
            _game_module(host.games_root, game, plugins),
        )
        return host.tasks.start(validate_payload(payload, set(host.allowed_games)))
    except TaskBlocked as exc:
        # 库迁移/接管期间冻结任务队列;这是临时状态,不是参数错误。
        raise InstallRefused(409, str(exc)) from None
    except ValueError as exc:
        # game 已在白名单内,validate_payload 不应失败;真失败也要给出可用原因。
        raise InstallRefused(400, str(exc)) from None
