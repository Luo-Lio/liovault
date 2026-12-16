"""采集任务的 runner 与 payload 契约。

任务 API 由主服务 ``host.server`` 在**同源 ``/api``** 上提供,本模块保留采集侧
的三件套供其装配:

- :func:`make_runner` —— 把任务 payload 映射成 :class:`~collector.pipeline.Scope`
  后调 ``collect``,``on_progress`` / ``should_cancel`` **原样透传**;
- :func:`make_verify_fn` —— 构造 ``game -> VerifyReport`` 的代际校验回调;
- :func:`validate_payload` —— payload schema 的唯一校验/归一化入口(未注册游戏必拒);
- :func:`discover_game_ids` —— 扫描 ``games/<id>/game.json`` 得到可用游戏集合。
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable, Set
from dataclasses import replace
from pathlib import Path
from typing import Any

from collector.download_index import (
    merge_bundle_measurements,
    merge_index_measurements,
    read_download_index,
)
from collector.pipeline import (
    Cancelled,
    ProgressEvent,
    Scope,
    ScopeAlternative,
    _overall_percent,
    collect,
)
from core.fsutil import atomic_write_json
from core.game_update_contract import (
    CancelRequested,
    cancelable_opener,
    timeout_opener,
)
from core.library.import_profile import (
    profile_for,
    validate_import_selection,
)
from core.module import has_optional_capability, optional_capability
from core.paths import default_cache_dir, default_catalog_cache_root, default_index_path
from core.registry import load_game_modules

__all__ = ["discover_game_ids", "make_runner", "make_verify_fn", "validate_payload"]

#: 通用清单刷新里单次网络读写的超时秒数。
#: 插件自带的刷新流程自己处理超时；只有走通用 ``fetch_snapshot`` 的模块需要
#: 这层兜底，否则官方 CDN 无响应时任务会一直停在「直拉官方清单」。
MANIFEST_NETWORK_TIMEOUT = 30.0

#: payload 的缺省值(``game`` 之外的所有键都有缺省;``limit=1`` 沿用 CLI 的保守缺省)。
PAYLOAD_DEFAULTS: dict[str, Any] = {
    "groups": [],
    "sections": [],
    "kinds": [],
    "prefixes": [],
    "alternatives": [],
    "limit": 1,
    "quality": "HighQuality",
    "layer": "general",
    "allow_version_change": False,
}

#: payload 的合法键集合(未知键一律拒绝,防止把来源字段带进任务)。
#: ``action`` 是任务动作(2026-10-26):缺省 = 采集;``refresh_index`` =
#: 绕过缓存强拉官方清单并重建下载清单(官方更新检测/跟进);``install`` =
#: 首次安装,先刷新官方下载清单再完整采集。
#: ``update_mode`` 只在 ``action=update`` 时有意义:``full`` = 全范围,
#: ``light`` = 基础资料(角色头像、名字与剧情列表);完整立绘、语音等由用户
#: 按需下载。``import`` = 从本地全量资源包按需导入(游戏清单见 :mod:`core.library.import_profile`);
#: ``repair`` = 把活树派生文档身份修复为当前激活代际。
PAYLOAD_KEYS = frozenset(
    {
        "game", "action", "update_mode", "selection", "story_keys",
        "package_path", "import_selection", "delete_package", "overlay",
        "delete_characters", "delete_stories", "repair_missing",
        *PAYLOAD_DEFAULTS,
    }
)

#: 允许的任务动作。``update`` = 游戏更新;``install`` = 首次安装;
#: ``import`` = 从本地资源包选择性导入并发布新代际;``repair`` = 修复派生文档身份。
ACTIONS = ("", "refresh_index", "update", "install", "import", "delete", "repair")

#: 资源包导入允许的分类按游戏在 :mod:`core.library.import_profile` 中定义。
#: 允许的更新模式。
UPDATE_MODES = ("full", "light", "batch")

#: 允许的成人层取值;``all`` 表示不限层(键里带层的条目两层都要,下载 UI 的
#: "立绘"同时拿普通与 R18 形态)。
LAYERS = ("general", "adult", "all")

#: 允许的质量取值。``all`` 表示不限质量层,供 DOTABYSS 这类要求首次全范围
#: 采集的模块使用(``Scope.quality`` 本来就接受 ``all``)。
QUALITIES = ("HighQuality", "LowQuality", "all")


def _require_str_list(value: Any, name: str) -> list[str]:
    """校验「字符串列表且每项非空」。

    Args:
        value: 待校验值。
        name: 字段名(用于错误信息)。

    Returns:
        list[str]: 新列表(与入参不共享可变状态)。

    Raises:
        ValueError: 不是 list,或存在非字符串/空串项。

    复杂度:
        时间 O(列表长度),空间 O(列表长度)。
    """
    if not isinstance(value, list):
        raise ValueError(f"{name} 必须是字符串列表")
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValueError(f"{name} 的每一项都必须是非空字符串")
    return list(value)


def _require_alternatives(value: Any) -> list[dict[str, list[str]]]:
    """校验候选条件组:非空对象列表,每项只含允许的字符串列表字段。

    Args:
        value: payload 里的 ``alternatives``。

    Returns:
        list[dict[str, list[str]]]: 归一化后的候选组(不共享入参可变状态)。

    Raises:
        ValueError: 不是列表、含非对象项、空对象、未知字段,或字段值不是
            非空字符串列表;``prefixes`` 还必须以 ``Assets/`` 开头。

    复杂度:
        时间 O(候选组条件总数),空间 O(同阶)。
    """
    if not isinstance(value, list):
        raise ValueError("alternatives 必须是对象列表")
    allowed = {"groups", "sections", "kinds", "prefixes", "keys"}
    result: list[dict[str, list[str]]] = []
    for position, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"alternatives[{position}] 必须是对象")
        unknown = sorted(set(item) - allowed)
        if unknown:
            raise ValueError(f"alternatives[{position}] 含未知字段: {unknown}")
        if not item:
            raise ValueError(f"alternatives[{position}] 不能为空对象")
        row: dict[str, list[str]] = {}
        for name, raw in item.items():
            values = _require_str_list(raw, f"alternatives[{position}].{name}")
            if name == "prefixes":
                for prefix in values:
                    if not prefix.startswith("Assets/"):
                        raise ValueError(
                            f"alternatives[{position}].prefixes 必须以 Assets/ 开头: {prefix!r}"
                        )
            row[name] = values
        result.append(row)
    return result


def _unique_nonempty_str_list(value: Any, name: str) -> list[str]:
    """校验非空字符串列表,并按首次出现顺序去重。"""
    values = _require_str_list(value, name)
    if not values:
        raise ValueError(f"{name} 不能为空")
    return list(dict.fromkeys(values))


def _validate_import_selection(raw: Any, game: str, module: Any) -> dict:
    """按插件入口声明的导入契约校验选择。"""
    profile = profile_for(game, module)
    if profile is None:
        raise ValueError(f"游戏 {game!r} 不支持资源包导入")
    return validate_import_selection(raw, profile)


def validate_payload(
    payload: Any,
    allowed_games: Set[str],
    *,
    module_resolver: Callable[[str], Any | None] | None = None,
) -> dict:
    """校验并归一化向导 payload。

    规则:未知键 → 拒;类型不符或越界 → 拒;``game`` 不在 ``allowed_games`` 内 → 拒
    (fail-closed:未注册游戏一律拒绝,不静默用缺省值兜底)。``limit`` 的 ``bool``
    会被显式排除 —— 它是 ``int`` 的子类,``True`` 不能被当成 ``1``。

    Args:
        payload: 请求体解析出的对象(必须是 ``dict``)。
        allowed_games: 允许采集的游戏 id 集合(空集 = 任何游戏都拒)。
        module_resolver: 按已注册游戏 id 返回插件入口；需要游戏专属校验时使用。

    Returns:
        dict: 补齐缺省值后的新 payload,键固定为 ``game`` / ``groups`` /
        ``sections`` / ``kinds`` / ``prefixes`` / ``limit`` / ``quality`` /
        ``layer`` / ``allow_version_change``。

    Raises:
        ValueError: 任一约束不满足(调用方转 400)。

    复杂度:
        时间 O(payload 大小),空间 O(payload 大小)。
    """
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是 JSON 对象")
    unknown = sorted(set(payload) - PAYLOAD_KEYS)
    if unknown:
        raise ValueError(f"未知字段: {unknown}")
    game = payload.get("game")
    if not isinstance(game, str) or not game:
        raise ValueError("game 必须是非空字符串")
    if game not in allowed_games:
        raise ValueError(f"未注册游戏: {game}")
    action = payload.get("action", "")
    if action not in ACTIONS:
        raise ValueError(f"action 必须是 {'/'.join(repr(item) for item in ACTIONS if item) or '空'}")
    if action == "repair":
        extra = sorted(set(payload) - {"game", "action"})
        if extra:
            raise ValueError(f"action=repair 不接受这些字段: {extra}")
        return {"action": "repair", "game": game}

    groups = _require_str_list(payload.get("groups", []), "groups")
    sections = _require_str_list(payload.get("sections", []), "sections")
    kinds = _require_str_list(payload.get("kinds", []), "kinds")
    prefixes = _require_str_list(payload.get("prefixes", []), "prefixes")
    # 前缀必须落在 ``Assets/`` 之内:非 ``Assets/`` 的键本来就不采集,静默收下
    # 只会让用户拿到一个「什么都没有」的范围而看不出写错了。
    for prefix in prefixes:
        if not prefix.startswith("Assets/"):
            raise ValueError(f"prefixes 的每一项都必须以 Assets/ 开头: {prefix!r}")
    alternatives = _require_alternatives(payload.get("alternatives", []))
    limit = payload.get("limit", PAYLOAD_DEFAULTS["limit"])
    # bool 是 int 的子类:显式排除,避免 True/False 被当成 1/0 通过。
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit 必须是整数")
    if limit < -1:
        raise ValueError("limit 不能小于 -1(0 = 不限)")
    quality = payload.get("quality", PAYLOAD_DEFAULTS["quality"])
    if quality not in QUALITIES:
        raise ValueError(f"quality 必须是 {'/'.join(QUALITIES)}")
    layer = payload.get("layer", PAYLOAD_DEFAULTS["layer"])
    if not isinstance(layer, str) or not layer:
        raise ValueError("layer 必须是非空字符串")
    if layer not in LAYERS:
        raise ValueError(f"layer 必须是 {'/'.join(LAYERS)}")
    allow_version_change = payload.get("allow_version_change", False)
    if not isinstance(allow_version_change, bool):
        raise ValueError("allow_version_change 必须是布尔值")
    update_mode = payload.get("update_mode", "")
    if update_mode not in ("", *UPDATE_MODES):
        raise ValueError(f"update_mode 必须是 {'/'.join(UPDATE_MODES)}")
    if action != "update" and update_mode:
        raise ValueError("update_mode 只能和 action=update 一起使用")
    if action == "update" and not update_mode:
        update_mode = "full"
    overlay = payload.get("overlay", False)
    if not isinstance(overlay, bool):
        raise ValueError("overlay 必须是布尔值")
    if overlay and action:
        raise ValueError("overlay 只能用于普通采集,不能和 action 一起使用")
    # 容忍旧代际缺文件:只在普通采集中有意义,且必须显式传布尔值。
    repair_missing = payload.get("repair_missing", False)
    if not isinstance(repair_missing, bool):
        raise ValueError("repair_missing 必须是布尔值")
    module = module_resolver(game) if module_resolver is not None else None

    if action == "delete":
        allowed_delete_keys = {
            "game", "action", "delete_characters", "delete_stories",
        }
        extra = sorted(set(payload) - allowed_delete_keys)
        if extra:
            raise ValueError(f"action=delete 不接受这些字段: {extra}")
        delete_characters = list(dict.fromkeys(_require_str_list(
            payload.get("delete_characters", []), "delete_characters"
        )))
        delete_stories = list(dict.fromkeys(_require_str_list(
            payload.get("delete_stories", []), "delete_stories"
        )))
        if not delete_characters and not delete_stories:
            raise ValueError("action=delete 至少需要一个角色或剧情键")
        if not callable(optional_capability(module, "validate_delete_selection")):
            raise ValueError(f"游戏 {game!r} 不支持资源删除")
        if not callable(optional_capability(module, "plan_delete")):
            raise ValueError(f"游戏 {game!r} 未提供资源删除选择器")
        for capability in ("build_derived", "filter_delete_artifacts", "filter_delete_overlay"):
            if not callable(optional_capability(module, capability)):
                raise ValueError(f"游戏 {game!r} 未提供删除所需能力: {capability}")
        optional_capability(module, "validate_delete_selection")(
            delete_characters, delete_stories
        )
        return {
            "action": "delete",
            "game": game,
            "delete_characters": delete_characters,
            "delete_stories": delete_stories,
        }

    delete_only = {"delete_characters", "delete_stories"}.intersection(payload)
    if delete_only:
        raise ValueError("delete_characters/delete_stories 只能用于 action=delete")

    if action == "install":
        forbidden = {
            "story_keys", "selection", "package_path", "import_selection", "delete_package",
        }.intersection(payload)
        if forbidden:
            raise ValueError(f"action=install 不接受这些字段: {sorted(forbidden)}")
        if allow_version_change is not True:
            raise ValueError("首次安装会重写官方下载清单,必须 allow_version_change=true")

    import_only = {"package_path", "import_selection", "delete_package"}
    if action != "import" and import_only.intersection(payload):
        raise ValueError("package_path/import_selection/delete_package 只能用于 action=import")
    if action == "import":
        if profile_for(game, module) is None:
            raise ValueError(f"游戏 {game!r} 不支持资源包导入")
        allowed_import_keys = {"game", "action", "package_path", "import_selection", "delete_package"}
        extra = sorted(set(payload) - allowed_import_keys)
        if extra:
            raise ValueError(f"导入任务不接受这些字段: {extra}")
        package_path = payload.get("package_path")
        if not isinstance(package_path, str) or not package_path.strip():
            raise ValueError("package_path 必须是非空路径字符串")
        import_selection = _validate_import_selection(
            payload.get("import_selection"), game, module
        )
        delete_package = payload.get("delete_package", False)
        if not isinstance(delete_package, bool):
            raise ValueError("delete_package 必须是布尔值")
        return {
            "action": "import",
            "game": game,
            "package_path": package_path.strip(),
            "import_selection": import_selection,
            "delete_package": delete_package,
        }

    story_keys = _require_str_list(payload.get("story_keys", []), "story_keys")
    if story_keys:
        if not callable(optional_capability(module, "expand_story_selection")):
            raise ValueError(f"游戏 {game!r} 不支持剧情选择采集")
        if action:
            raise ValueError("story_keys 只能用于普通采集,不能和 action 一起使用")
        if groups or sections or kinds or prefixes or alternatives:
            raise ValueError(
                "story_keys 不能和 groups/sections/kinds/prefixes/alternatives 一起使用"
            )
        if limit != 0 or quality != "all" or layer != "all":
            raise ValueError("story_keys 采集要求 limit=0、quality=all、layer=all")
    selection = None
    if update_mode == "batch":
        raw_selection = payload.get("selection")
        validator = optional_capability(module, "validate_update_selection")
        if not callable(validator):
            raise ValueError(f"游戏 {game!r} 不支持批量更新")
        selection = validator(raw_selection)
    elif "selection" in payload:
        raise ValueError("selection 只能用于 update_mode=batch")
    if action == "update" and update_mode == "full" and (
        groups
        or sections
        or kinds
        or prefixes
        or alternatives
        or limit != 0
        or quality != "all"
        or layer != "all"
        or allow_version_change is not True
    ):
        raise ValueError(
            "action=update 的完整更新必须是全范围:不限制 group/section/kind/prefix,"
            "limit=0,quality=all,layer=all,allow_version_change=true"
        )
    if action == "update" and update_mode == "light" and allow_version_change is not True:
        raise ValueError("轻量更新会重写官方下载清单,必须 allow_version_change=true")
    result = {
        "action": action,
        "game": game,
        "groups": groups,
        "sections": sections,
        "kinds": kinds,
        "prefixes": prefixes,
        "alternatives": alternatives,
        "limit": limit,
        "quality": quality,
        "layer": layer,
        "allow_version_change": allow_version_change,
        "overlay": overlay,
    }
    if action == "update":
        result["update_mode"] = update_mode
    if selection is not None:
        result["selection"] = selection
    if story_keys:
        result["story_keys"] = story_keys
    if repair_missing:
        result["repair_missing"] = True
    return result


def discover_game_ids(games_root: Path, *, plugins: Any | None = None) -> set[str]:
    """扫描 ``games/<id>/game.json`` 与插件清单得到可用游戏集合。

    只认「目录 + ``game.json``」两者齐备的游戏:空目录或缺 ``game.json`` 的目录
    **不算**游戏(与 ``host.registry`` 的 ``gameError`` 口径一致)。插件管理器提供
    目录外的已安装插件 id。

    Args:
        games_root: 游戏注册目录(``games/``)。
        plugins: 可选的插件管理器。

    Returns:
        set[str]: 游戏 id 集合;目录不存在且没有插件时为**空集**。

    复杂度:
        时间 O(游戏数 + 一次 glob),空间 O(游戏数)。
    """
    root = Path(games_root)
    ids = {path.parent.name for path in root.glob("*/game.json") if path.is_file()} if root.is_dir() else set()
    if plugins is not None:
        ids.update(plugins.ids())
    return ids


def _load_game_modules(games_root: Path, plugins: Any | None):
    """按是否存在插件管理器选择兼容的模块加载调用。"""
    if plugins is None:
        return load_game_modules(Path(games_root))
    return load_game_modules(Path(games_root), plugins=plugins)


def _accepts_keyword(function: Any, name: str) -> bool:
    """判断可调用对象是否接受某个关键字参数。

    插件清单刷新接口是可选能力，不同插件可能只实现旧签名。首次安装标记
    只能传给声明了该参数的实现，不能靠捕获 ``TypeError`` 猜测，否则会把
    实现内部的类型错误当成「不支持」吞掉。
    """
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    if name in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _game_cdn(game: str, games_root: Path, *, plugins: Any | None = None) -> str:
    """解析游戏的 CDN 根地址(``make_runner`` 的 ``cdn=None`` 路径)。

    从入口对象的 ``CDN`` 能力读取；没有时 fail-closed，不用空地址去联网。

    Args:
        game: 游戏 id。
        games_root: 游戏注册目录。
        plugins: 可选的插件管理器。

    Returns:
        str: CDN 根地址。

    Raises:
        ValueError: 游戏未注册,或模块没有可用的 CDN 默认值(fail-closed:
            不静默用空地址去联网)。

    复杂度:
        时间 O(游戏数 + 模块导入),空间 O(游戏数)。
    """
    root = Path(games_root)
    entry = _load_game_modules(root, plugins).get(game)
    if entry is None:
        raise ValueError(f"未注册游戏: {game}")
    configured = optional_capability(entry, "CDN")
    if isinstance(configured, str) and configured:
        return configured
    raise ValueError(f"游戏 {game!r} 未提供 CDN,请显式传入 cdn")


def _required_optional_callable(module: Any, name: str) -> Callable:
    """读取刷新流程所需的可选函数；缺失或类型错误时给出明确错误。"""
    value = optional_capability(module, name)
    if not callable(value):
        raise ValueError(f"游戏模块未提供可用的可选能力: {name}")
    return value


def _collect_module(
    game: str,
    games_root: Path,
    index_path: Path,
    cache_dir: Path,
    cdn: str,
    update_task: bool = False,
    *,
    plugins: Any | None = None,
    document: dict[str, Any] | None = None,
) -> Any | None:
    """构造需要绑定快照的采集模块(DOTABYSS 这类),否则返回基础模块。

    通用采集默认由 :func:`collector.pipeline._resolve_module` 从注册表取模块,
    但 DOTABYSS 的取包要求模块持有与下载清单同源的 catalog。游戏模块可以提供
    ``build_collect_module(index_path, cache_dir, cdn)`` 钩子来装配自己的实例。
    TSKX 更新任务会额外绑定刚刷新的完整单位覆盖清单。没有钩子时返回基础入口,
    让流水线不必再按内置目录查找插件模块。

    Args:
        game: 游戏 id。
        games_root: 游戏注册目录。
        index_path: 下载清单路径。
        cache_dir: 下载缓存目录。
        cdn: CDN 根地址。
        update_task: 是否 TSKX 更新任务。
        plugins: 可选的插件管理器。
        document: 已解析的下载清单；插件钩子接受时直接复用，不再读盘。

    Returns:
        Any | None: 绑定好的模块或基础模块;游戏没有入口时为 ``None``。

    Raises:
        ValueError: 游戏模块的钩子拒绝当前清单(例如 catalog 版本不一致)。

    复杂度:
        时间 O(游戏数 + 钩子成本),空间 O(1)。
    """
    entry = _load_game_modules(games_root, plugins).get(game)
    builder = optional_capability(entry, "build_collect_module")
    if not callable(builder):
        return entry
    kwargs = {"index_path": index_path, "cache_dir": cache_dir, "cdn": cdn}
    if optional_capability(entry, "collect_module_update_task") is True and update_task:
        kwargs["update_task"] = True
    if document is not None and _accepts_keyword(builder, "document"):
        kwargs["document"] = document
    return builder(**kwargs)


def _story_program_has_text(derived_root: Path, story_key: str) -> bool:
    """本机剧情程序是否已经有可播放内容。

    下载清单落后时，新角色剧情可能只有主数据、没有脚本条目；如果本机程序
    仍为空壳，就不能把任务放过去假装下载成功。已有内容的剧情允许只补素材。

    Args:
        derived_root: 游戏活树的 ``derived`` 目录。
        story_key: 剧情键。

    Returns:
        bool: 程序存在且 ``commands`` 或 ``events`` 非空时为 ``True``。

    复杂度:
        时间/空间 O(单个剧情程序大小)。
    """
    if not story_key or "/" in story_key or "\\" in story_key:
        return False
    path = Path(derived_root) / "stories" / f"{story_key}.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError):
        return False
    if not isinstance(document, dict):
        return False
    for field in ("commands", "events"):
        value = document.get(field)
        if isinstance(value, list) and value:
            return True
    return False


def make_runner(
    *,
    library_root: str | Path,
    cache_dir: str | Path | None = None,
    index_path: str | Path | None = None,
    games_root: str | Path,
    cdn: str | None = None,
    opener=None,
    prune_keep: int = 3,
    download_workers: int | Callable[[], int] = 1,
    plugins: Any | None = None,
) -> Callable[[dict, Callable, Callable], str]:
    """构造任务系统的采集 runner(``payload → Scope → collect``)。

    runner 契约与 :class:`~collector.tasks.TaskManager` 一致:``runner(payload,
    on_progress, should_cancel) -> 新代际 id``,两个回调**原样透传**给
    :func:`~collector.pipeline.collect`(取消与进度都由流水线自己按检查点处理)。

    Args:
        library_root: 库根目录(采集写入目标)。
        cache_dir: bundle 缓存目录;``None`` → 按任务里的 game 取
            :func:`~collector.paths.default_cache_dir`。
        index_path: 下载清单路径;``None`` → 按任务里的 game 取
            :func:`~collector.paths.default_index_path`。
        games_root: 游戏注册目录(``cdn=None`` 时用于解析缺省 CDN)。
        cdn: bundle CDN 根地址;``None`` → 由 :func:`_game_cdn` 从游戏模块解析。
        opener: 可注入的 urllib opener;**默认测试必须传离线 opener**(I2)。
        prune_keep: 采集成功后保留的旧代际个数(来自服务设置)。
        download_workers: 下载并发数;``1`` 为串行(命令行缺省)。传可调用对象时
            **每个任务开始时**取值,服务侧因此能在运行中修改设置后立即生效。
        plugins: 可选的插件管理器;插件模块通过它解析并注入采集流水线。

    Returns:
        Callable[[dict, Callable, Callable], str]: 采集 runner;返回新代际 id。

    复杂度:
        构造 O(1);每次调用与 :func:`collector.pipeline.collect` 相同。
    """

    def runner(payload: dict, on_progress, should_cancel) -> str:
        """执行一次采集并返回新代际 id。

        Args:
            payload: 已由 :func:`validate_payload` 归一化的任务参数。
            on_progress: 进度回调(原样透传给 ``collect``)。
            should_cancel: 协作式取消谓词(原样透传给 ``collect``)。

        Returns:
            str: 新激活代际 id。

        复杂度:
            与 :func:`collector.pipeline.collect` 相同。
        """
        game = str(payload["game"])
        action = payload.get("action")
        if action == "repair":
            from collector.pipeline.repair import repair_derived_identity

            return repair_derived_identity(
                library_root,
                game,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )
        # 并发数按任务现取:服务侧改了设置后,下一次下载立即生效。
        workers = download_workers() if callable(download_workers) else download_workers
        # 路径按任务里的游戏解析:同一个 runner 可以服务多个游戏,默认清单落在
        # data/index/<game>,默认缓存落在 data/cache/<game>。
        task_index = (Path(index_path) if index_path is not None else default_index_path(game)).resolve()
        overlay = bool(payload.get("overlay", False))
        entry = _load_game_modules(Path(games_root), plugins).get(game)
        if action == "delete":
            from collector.pipeline.delete import delete_selected

            if entry is None:
                raise ValueError(f"未注册游戏: {game}")
            return delete_selected(
                library_root,
                game,
                entry,
                payload["delete_characters"],
                payload["delete_stories"],
                on_progress=on_progress,
                should_cancel=should_cancel,
                prune_keep=prune_keep,
            )
        if action == "import":
            # 资源包导入不走采集流水线:直接读包内索引与派生文件,复制选中文件后
            # 发布新代际。取消与进度语义与原 runner 一致。
            from tools.library_import import run_import_task

            return run_import_task(
                library_root=library_root,
                payload=payload,
                module=entry,
                on_progress=on_progress,
                should_cancel=should_cancel,
            )
        if action == "refresh_index":
            # 刷新清单要的是清单缓存根(fetch_snapshot 会再拼 catalog/),不是
            # collect 用的 bundle 目录;显式传入时沿用调用方的值。
            catalog_root = (
                default_catalog_cache_root(game) if cache_dir is None else Path(cache_dir)
            ).resolve()
            return refresh_index_manifest(
                game, cdn or _game_cdn(game, Path(games_root), plugins=plugins),
                catalog_root, task_index, opener=opener,
                on_progress=on_progress, should_cancel=should_cancel,
                library_root=library_root,
                games_root=Path(games_root),
                plugins=plugins,
            )
        if action in {"update", "install"}:
            update_task = optional_capability(entry, "run_update_task")
            if callable(update_task):
                # 插件自带更新任务(例如按官方 catalog 增量建库),不要求主程序
                # 认识具体游戏 id。
                return update_task(
                    library_root=library_root,
                    cache_root=cache_dir,
                    payload=payload,
                    on_progress=on_progress,
                    should_cancel=should_cancel,
                    workers=workers,
                    prune_keep=prune_keep,
                )
        task_cache = (Path(cache_dir) if cache_dir is not None else default_cache_dir(game)).resolve()
        cdn_base = cdn or _game_cdn(game, Path(games_root), plugins=plugins)
        collect_opener = opener
        if collect_opener is None:
            opener_factory = optional_capability(entry, "collect_opener")
            if callable(opener_factory):
                # 有些官方 CDN 只接受特定 TLS 配置；由插件提供 opener,主程序
                # 不再按游戏 id 写分支。
                collect_opener = opener_factory()
        if action in {"update", "install"}:
            # 游戏更新是「刷新清单 + 全范围采集」一条任务:先让下载清单跟上官方
            # 快照,再让采集流水线合并并发布新代际。旧代理由 prune_keep 保留。
            catalog_root = (
                default_catalog_cache_root(game) if cache_dir is None else Path(cache_dir)
            ).resolve()
            refresh_index_manifest(
                game, cdn_base, catalog_root, task_index, opener=opener,
                on_progress=on_progress, emit_progress=False,
                should_cancel=should_cancel,
                library_root=library_root,
                games_root=Path(games_root),
                plugins=plugins,
                fresh_install=action == "install",
            )
        scope = Scope(
            groups=list(payload.get("groups", [])),
            sections=list(payload.get("sections", [])),
            kinds=list(payload.get("kinds", [])),
            prefixes=tuple(payload.get("prefixes", [])),
            alternatives=tuple(
                ScopeAlternative(
                    groups=tuple(item.get("groups", [])),
                    sections=tuple(item.get("sections", [])),
                    kinds=tuple(item.get("kinds", [])),
                    prefixes=tuple(item.get("prefixes", [])),
                    keys=tuple(item.get("keys", [])),
                )
                for item in payload.get("alternatives", [])
            ),
            limit=int(payload.get("limit", PAYLOAD_DEFAULTS["limit"])),
            quality=str(payload.get("quality", PAYLOAD_DEFAULTS["quality"])),
            layer=str(payload.get("layer", PAYLOAD_DEFAULTS["layer"])),
        )
        story_keys = list(payload.get("story_keys") or [])
        if story_keys:
            # 剧情键本身不在下载清单里,要先用本地派生程序展开成「脚本 + 引用素材」
            # 的精确条目 key 集合。程序缺失时仍保留脚本键,让任务至少能补脚本。
            if not task_index.is_file():
                raise ValueError(f"下载清单不存在: {task_index};先更新下载清单")
            document = json.loads(task_index.read_text(encoding="utf-8"))
            entries = document.get("entries") if isinstance(document, dict) else None
            if not isinstance(entries, list):
                raise ValueError(f"下载清单格式不合法: {task_index}")
            expand_story_selection = optional_capability(entry, "expand_story_selection")
            if not callable(expand_story_selection):
                raise ValueError(f"游戏 {game!r} 不支持剧情选择采集")
            from core.library.layout import active_game_root

            derived_root = active_game_root(library_root, game) / "derived"
            expanded, missing, unavailable = expand_story_selection(
                derived_root, entries, story_keys
            )
            known = {
                str(entry.get("key"))
                for entry in entries
                if isinstance(entry, dict) and entry.get("key")
            }
            if unavailable:
                names = "、".join(unavailable[:5])
                if len(unavailable) > 5:
                    names += f" 等 {len(unavailable)} 段"
                raise ValueError(
                    f"所选剧情缺少可下载脚本: {names};先更新下载清单"
                )
            if not any(key in known for key in expanded):
                raise ValueError("所选剧情不在当前下载清单里;先更新下载清单")
            scope = replace(
                scope,
                groups=[],
                sections=[],
                kinds=[],
                prefixes=(),
                keys=tuple(sorted(expanded)),
                limit=0,
                quality="all",
                layer="all",
            )
            if on_progress is not None:
                message = f"按剧情展开 {len(expanded)} 个下载条目"
                if missing:
                    message += f";{len(missing)} 段剧情缺派生程序,只补脚本"
                on_progress(
                    ProgressEvent(
                        "select", 1, 1, message, percent=_overall_percent("select", 1, 1)
                    )
                )
        # 清单只读一次：模块装配与采集共用同一份解析结果。更新任务在这之前
        # 刚刷新过清单，文件已经是最终版本；缺失时交给 collect 报原有错误。
        document = read_download_index(task_index) if task_index.is_file() else None
        index = collect(
            library_root,
            game,
            scope,
            cdn_base,
            task_cache,
            task_index,
            opener=collect_opener,
            allow_version_change=bool(payload.get("allow_version_change", False)),
            on_progress=on_progress,
            should_cancel=should_cancel,
            prune_keep=prune_keep,
            download_workers=workers,
            # 更新任务允许个别包失效：坏包相关条目沿用旧代际，其余照常发布。
            # 首次采集与整代重建仍由流水线要求全部成功。
            partial_downloads=action == "update",
            overlay=overlay,
            tolerate_missing=bool(payload.get("repair_missing", False)),
            document=document,
            module=_collect_module(
                game,
                Path(games_root),
                task_index,
                task_cache,
                cdn_base,
                action in {"update", "install"},
                document=document,
                **({"plugins": plugins} if plugins is not None else {}),
            ),
        )
        return index.generation

    return runner


def refresh_index_manifest(
    game: str,
    cdn: str,
    cache_dir: str | Path,
    index_path: str | Path,
    *,
    opener=None,
    on_progress=None,
    emit_progress: bool = True,
    library_root: str | Path | None = None,
    games_root: str | Path | None = None,
    plugins: Any | None = None,
    fresh_install: bool = False,
    should_cancel: Any | None = None,
) -> str:
    """绕过缓存强拉官方清单并重建下载清单,返回版本对比结论。

    官方更新检测的锚点是 ``asset_version``(两份 catalog 内容派生)与 catalog hash。
    只有下载清单和当前官方身份的两个字段都匹配时,才沿用旧清单摘要;active index
    的 ``source.asset_version`` 与 ``source.catalog_hash`` 也必须精确匹配当前身份
    才能回填。身份变化时摘要保持为空,让后续流水线重新检查并导出 bundle。版本一致时
    通常不重写本地清单;若 TSKX 旧清单缺少可信的完整覆盖元数据,则从当前双目录快照
    全量重建。相同身份返回 ``"已是最新 <短码>"``;有更新时返回
    ``"本地 <旧短码> → 官方 <新短码>"``。DOTABYSS 分支比较可寻址键集合,并固定走
    TLS 1.3 直连官方 CDN,不使用调用方传入的通用 opener。

    Args:
        game: 游戏 id。
        cdn: bundle CDN 根地址。
        cache_dir: 清单缓存根(``fetch_snapshot`` 内部拼 ``catalog/``)。
        index_path: 下载清单路径(重建后后续采集任务自动用新版)。
        opener: 可注入 opener(测试);``None`` 用无代理直连。
        on_progress: 进度回调(刷新动作简单,只发一条事件)。
        emit_progress: ``False`` 时不发进度事件;更新任务用它,避免刷新阶段的
            一次性事件冒充整条任务的真实下载进度。
        library_root: 库根;给出时仅在 active index 来源身份与当前官方身份一致时,
            使用 ``source_bundles`` 摘要兜底补全清单。
        games_root: 内置游戏目录;``None`` 时按发布目录推导。
        plugins: 可选的插件管理器;插件模块按它解析。
        fresh_install: 首次安装任务时为 ``True``。插件若声明了
            ``fresh_install`` 参数，会收到该标记，用它跳过本机旧 catalog，
            只按公开目录建首份下载清单。
        should_cancel: 协作式取消谓词；为真时抛采集层的 ``Cancelled``。
            通用快照读取会在响应体块间检查，插件刷新若声明了同名参数也会收到。

    Returns:
        str: 版本对比结论(任务记录的 ``generation`` 字段)。

    Raises:
        Cancelled: ``should_cancel()`` 在任一检查点返回真。
        RuntimeError: 官方清单拉取失败。

    复杂度:
        时间 O(清单大小 × 2),空间同阶。
    """
    import json as json_module
    from pathlib import Path as PathType

    def check_cancel() -> None:
        """在阶段边界响应取消请求。"""
        if should_cancel is not None and should_cancel():
            raise Cancelled("用户取消")

    root = (
        PathType(games_root)
        if games_root is not None
        else PathType(__file__).resolve().parents[1] / "games"
    )
    check_cancel()
    entry = _load_game_modules(root, plugins).get(game)
    refresh = optional_capability(entry, "refresh_download_manifest")
    if callable(refresh):
        # 插件自带官方清单刷新流程(例如特殊 TLS 或清单格式),主程序不再按
        # 游戏 id 写分支。首次安装标记只传给声明了该参数的插件，旧插件仍按
        # 原签名调用。
        options: dict[str, Any] = {
            "on_progress": on_progress if emit_progress else None,
        }
        if fresh_install and _accepts_keyword(refresh, "fresh_install"):
            options["fresh_install"] = True
        if should_cancel is not None and _accepts_keyword(refresh, "should_cancel"):
            options["should_cancel"] = should_cancel
        try:
            conclusion, doc, _candidate = refresh(
                cdn,
                cache_dir,
                index_path,
                **options,
            )
        except CancelRequested as exc:
            raise Cancelled("用户取消") from exc
        check_cancel()
        # 插件只负责按 catalog 重建清单；catalog 本身不含 bundle 摘要。已安装
        # 库存在且索引身份与本次官方身份一致时，用 active index 的
        # ``source_bundles`` 把 sha256 补回去，否则增量复用会判定旧包全部
        # 不可复用，规则小改动也会引起整库重下。
        if (
            library_root is not None
            and isinstance(doc, dict)
            and isinstance(doc.get("entries"), list)
        ):
            check_cancel()
            indexed = _fill_index_digests(library_root, game, doc)
            if indexed:
                atomic_write_json(PathType(index_path), doc)
                if on_progress is not None and emit_progress:
                    on_progress(ProgressEvent(
                        "merge", 1, 1,
                        f"从当前索引补入 {indexed} 个 bundle 的摘要",
                    ))
        return conclusion

    if opener is None:
        from collector.fetch import no_proxy_opener

        opener = no_proxy_opener()
    # 通用 fetch_snapshot 不接收超时参数，给 opener 补默认值；官方清单请求
    # 卡住时任务应以失败结束，而不是永远停在下载阶段。取消检查放在响应体
    # 读取的块间，卡住时由超时兜底，正常传输中则能立即中断。
    opener = timeout_opener(opener, MANIFEST_NETWORK_TIMEOUT)
    opener = cancelable_opener(opener, should_cancel)
    module = _load_game_modules(root, plugins).get(game)
    if module is None:
        raise ValueError(f"未知游戏 {game!r}")

    def notify(phase: str, message: str) -> None:
        if on_progress is not None and emit_progress:
            on_progress(ProgressEvent(phase, 1, 1, message, percent=_overall_percent(phase, 1, 1)))

    notify("download", "直拉官方清单(绕过缓存)…")
    fetch_snapshot = _required_optional_callable(module, "fetch_snapshot")
    get_asset_version = _required_optional_callable(module, "asset_version")
    check_cancel()
    try:
        snapshot = fetch_snapshot(cdn, cache_dir, opener, refresh=True)
    except CancelRequested as exc:
        raise Cancelled("用户取消") from exc
    check_cancel()
    official = get_asset_version(snapshot["main_bytes"], snapshot["sound_bytes"])
    official_identity = {
        "source_asset_version": official,
        "catalog_hash": snapshot.get("hash_text"),
    }

    old = ""
    old_doc: dict[str, Any] | None = None
    target = PathType(index_path)
    if target.is_file():
        try:
            old_doc = json_module.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old_doc = None
        if isinstance(old_doc, dict):
            old = str(old_doc.get("source_asset_version") or "")
    # 官方版本没变也可能因为分类规则更新而需要重投影（例如 TSKX 跳过
    # 公开 CDN 上不存在的着色器包）。规则版本不一致时走下面的重建路径。
    projection_current = (
        not isinstance(old_doc, dict)
        or old_doc.get("rules_version")
        == optional_capability(module, "MANIFEST_RULES_VERSION")
    )
    if (
        old == official
        and _same_download_identity(old_doc, official_identity)
        and projection_current
    ):
        rebuild_unit_coverage = (
            optional_capability(module, "unit_resource_coverage") is True
            and isinstance(old_doc, dict)
            and not _has_valid_unit_resource_ids(old_doc)
            and has_optional_capability(module, "parse_catalogs")
            and has_optional_capability(module, "plan_for_keys")
            and has_optional_capability(module, "build_download_manifest")
        )
        if rebuild_unit_coverage:
            notify("export", "扫描完整双目录 catalog 键并补全单位资源覆盖摘要…")
            parse_catalogs = _required_optional_callable(module, "parse_catalogs")
            plan_for_keys = _required_optional_callable(module, "plan_for_keys")
            build_download_manifest = _required_optional_callable(
                module, "build_download_manifest"
            )
            catalog = parse_catalogs(
                snapshot["main_bytes"], snapshot["sound_bytes"]
            )
            keys = [value for _, kind, value in catalog.keys if kind == "str"]
            plan = plan_for_keys(catalog, keys)
            document = build_download_manifest(
                snapshot, plan, getattr(plan, "skipped", 0)
            )
            # 版本变化也继承旧摘要:包名是内容寻址的 32 位十六进制,
            # 同名包只在官方重发时才会换内容;下载阶段对这些继承摘要
            # 不做预期哈希校验,接受实测新哈希并回写。
            carried = merge_bundle_measurements(
                old_doc or {}, document, mark_inherited=True
            )
            if carried:
                notify("merge", f"沿用 {carried} 个未变化 bundle 的摘要")
            if library_root is not None:
                check_cancel()
                indexed = _fill_index_digests(library_root, game, document)
                if indexed:
                    notify("merge", f"从当前索引补入 {indexed} 个 bundle 的摘要")
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(target, document)
            notify("publish", f"清单单位资源覆盖摘要已补全 → {official[:12]}")
            return f"已是最新 {official[:12]}"

        # 版本没变也要修一次摘要：上一次刷新可能已经按 catalog 重建过清单，
        # 把 sha256/bytes 清空了。不补回来，下一次采集仍会把全部条目重新导出。
        check_cancel()
        repaired = (
            _fill_index_digests(library_root, game, old_doc)
            if isinstance(old_doc, dict) and library_root is not None
            else 0
        )
        if repaired:
            atomic_write_json(target, old_doc)
            notify("merge", f"从当前索引补入 {repaired} 个 bundle 的摘要")
            notify("publish", f"清单摘要已补全 → {official[:12]}")
        else:
            notify("merge", "官方清单与本地一致")
        return f"已是最新 {official[:12]}"

    notify("export", "解析官方清单并重建下载清单…")
    parse_catalogs = _required_optional_callable(module, "parse_catalogs")
    plan_for_keys = _required_optional_callable(module, "plan_for_keys")
    build_download_manifest = _required_optional_callable(module, "build_download_manifest")
    check_cancel()
    catalog = parse_catalogs(snapshot["main_bytes"], snapshot["sound_bytes"])
    check_cancel()
    keys = [value for _, kind, value in catalog.keys if kind == "str"]
    plan = plan_for_keys(catalog, keys)
    check_cancel()
    doc = build_download_manifest(snapshot, plan, getattr(plan, "skipped", 0))
    # 同 :func:`merge_bundle_measurements` 的跨版本继承说明。
    carried = merge_bundle_measurements(old_doc or {}, doc, mark_inherited=True)
    if carried:
        notify("merge", f"沿用 {carried} 个未变化 bundle 的摘要")
    if library_root is not None:
        check_cancel()
        indexed = _fill_index_digests(library_root, game, doc)
        if indexed:
            notify("merge", f"从当前索引补入 {indexed} 个 bundle 的摘要")
    check_cancel()
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, doc)
    notify("publish", f"清单已更新 → {official[:12]}")
    if old == official:
        return f"已是最新 {official[:12]}"
    return f"{old[:12] or '无'} → {official[:12]}"


def _has_valid_unit_resource_ids(document: dict[str, Any]) -> bool:
    """校验导入器可信任的完整单位资源覆盖元数据。

    Args:
        document: TSKX 下载清单。

    Returns:
        bool: 来源身份、entries 与 ID 数组都符合导入端契约时为 ``True``。
    """
    if type(document.get("schema")) is not int or document.get("schema") != 1:
        return False
    source_version = document.get("source_asset_version")
    if not isinstance(source_version, str) or re.fullmatch(
        r"[a-f0-9]{64}-[a-f0-9]{64}", source_version
    ) is None:
        return False
    catalog_hash = document.get("catalog_hash")
    if not isinstance(catalog_hash, str) or not catalog_hash.strip():
        return False
    entries = document.get("entries")
    if not isinstance(entries, list) or any(
        not isinstance(entry, dict)
        or any(
            not isinstance(entry.get(field), str) or not entry[field].strip()
            for field in ("key", "kind", "group")
        )
        for entry in entries
    ):
        return False
    unit_ids = document.get("unitResourceIds")
    if not isinstance(unit_ids, list):
        return False
    if any(
        not isinstance(unit_id, str)
        or re.fullmatch(r"[1-9][0-9]*", unit_id) is None
        for unit_id in unit_ids
    ):
        return False
    return len(set(unit_ids)) == len(unit_ids)


def _same_download_identity(left: Any, right: Any) -> bool:
    """两个下载清单的资源版本与 catalog hash 均明确且相同。"""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    asset_version = left.get("source_asset_version")
    catalog_hash = left.get("catalog_hash")
    return (
        isinstance(asset_version, str)
        and bool(asset_version)
        and asset_version == right.get("source_asset_version")
        and isinstance(catalog_hash, str)
        and bool(catalog_hash)
        and catalog_hash == right.get("catalog_hash")
    )


def _fill_index_digests(
    library_root: str | Path,
    game: str,
    document: dict[str, Any],
) -> int:
    """用 active index 的 ``source_bundles`` 按包名补全下载清单 SHA-256。

    库未安装、清单不可读或索引损坏时返回 0；这是增量复用的优化，不应让
    清单刷新本身失败。索引与本次官方清单不必同版本：bundle 名是内容寻址的
    32 位十六进制，同名包的旧摘要可跨版本沿用；补入的引用带
    ``sha256Inherited``，官方同名重发时由下载阶段接受实测新哈希。

    Args:
        library_root: 资源库根目录。
        game: 单段游戏 ID。
        document: 下载清单对象；函数就地修改它的 ``bundle_refs``。

    Returns:
        int: 实际补入的引用数量。

    复杂度:
        时间 O(索引条目数 + 清单引用数)，空间 O(索引里的包名数)。
    """
    import json as json_module

    from core.library.layout import active_index_path
    from core.library.schema import IncompatibleLibrary

    try:
        index_doc = json_module.loads(
            active_index_path(library_root, game).read_text(encoding="utf-8")
        )
    except (OSError, TypeError, ValueError, AttributeError, IncompatibleLibrary):
        return 0
    if not isinstance(index_doc, dict):
        return 0
    return merge_index_measurements(index_doc, document, mark_inherited=True)


def make_verify_fn(library_root: str | Path) -> Callable[[str], Any]:
    """构造 ``game -> VerifyReport`` 的代际校验回调(主服务 ``/api/verify`` 用)。

    Args:
        library_root: 库根目录(读 ``manifest.json`` 定位激活代际)。

    Returns:
        Callable[[str], Any]: 校验回调;当前代际缺失时返回失败的报告,
            与 ``collector.cli._verify_fn`` 同一口径。

    复杂度:
        构造 O(1);每次调用 O(index 大小 + 文件总字节数)。
    """

    def verify_fn(game: str) -> Any:
        """校验 ``game`` 当前激活代际。

        Args:
            game: 游戏 id。

        Returns:
            Any: :class:`~core.library.verify.VerifyReport`。

        复杂度:
            与 :func:`core.library.verify.verify_generation` 相同。
        """
        from core.library.manifest import read_manifest
        from core.library.verify import VerifyReport, verify_generation

        current = read_manifest(library_root)
        item = next((g for g in current.games if g.id == game), None) if current else None
        if item is None:
            return VerifyReport(ok=False, checked=0, failures=["未找到当前代际"], warnings=[])
        return verify_generation(library_root, game, item.generation)

    return verify_fn
