"""发现游戏插件，并载入其模块与可选更新 provider。

内置插件清单位于 ``games/<id>/plugin.json``，已安装插件清单位于可写的
``plugins/<id>/plugin.json``；两者通过 ``PluginManager.plugins()`` 汇总。
``games/index.json`` 当前是空挂载点，仍保留读取旧声明的兼容逻辑；插件清单会
覆盖相同 id 的旧声明。现在新增游戏只需新增或安装插件，不需要修改核心，也不
需要向 ``games/index.json`` 添加声明。传入的 ``games_root`` 主要用于定位内置插件
目录与读取旧声明。
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from core.game_update_contract import UpdateMode, UpdateProvider
from core.module import (
    OPTIONAL_CALLABLES,
    OPTIONAL_FLAGS,
    OPTIONAL_INTS,
    OPTIONAL_STRINGS,
    GameModule,
)

if TYPE_CHECKING:
    from core.plugins import PluginManager

# games/index.json 的格式版本;不认识的版本一律报错(不得静默当成"没有游戏")。
SCHEMA = 1

# 注册检查必须齐备的方法。
REQUIRED_METHODS = (
    "discover",
    "parse_catalog",
    "classify",
    "plan_dependencies",
    "convert",
    "build_story",
    "native_ui",
)

_MISSING = object()


def _validate_optional_capabilities(obj: object, entry: str = "游戏模块") -> None:
    """校验已声明的可选能力类型；未声明的能力不影响注册。

    Args:
        obj: 游戏模块入口对象。
        entry: 入口标识，用于构造错误信息。

    Raises:
        TypeError: 已声明的可选能力类型与集中式契约不符。
    """
    validators: dict[str, tuple[frozenset[str], Callable[[object], bool]]] = {
        "callable": (OPTIONAL_CALLABLES, callable),
        "bool": (OPTIONAL_FLAGS, lambda value: type(value) is bool),
        "str": (OPTIONAL_STRINGS, lambda value: isinstance(value, str)),
        "int (不含 bool)": (
            OPTIONAL_INTS,
            lambda value: isinstance(value, int) and not isinstance(value, bool),
        ),
    }
    names = set().union(*(group for group, _valid in validators.values()))
    for name in sorted(names):
        value = getattr(obj, name, _MISSING)
        if value is _MISSING:
            continue
        if not any(
            name in group and valid(value)
            for group, valid in validators.values()
        ):
            expected = " 或 ".join(
                expected for expected, (group, _valid) in validators.items() if name in group
            )
            raise TypeError(
                f"{entry} 的可选能力 {name} 类型错误:期望 {expected},"
                f"实际为 {type(value).__name__}"
            )


def load_game_modules(
    games_root: Path,
    *,
    plugins: PluginManager | None = None,
) -> dict[str, GameModule]:
    """载入旧注册表与已发现插件声明的全部游戏模块。

    首先读取 ``games_root/index.json``（当前为空挂载点，兼容旧声明），再从
    ``PluginManager.plugins()`` 获取内置和已安装插件的清单；插件条目覆盖相同 id
    的旧声明。内置插件从 ``games/<id>/plugin.json`` 发现，已安装插件从可写的
    ``plugins/<id>/plugin.json`` 发现。

    Args:
        games_root: ``games/`` 目录，主要作为内置插件目录和旧 ``index.json`` 声明入口。
        plugins: 可选的插件管理器；汇总内置与已安装插件，条目覆盖同 id 的旧声明。

    Returns:
        dict[str, GameModule]: ``游戏 id -> 模块对象``;``games_root`` 不存在且没有
        插件时返回 ``{}``。

    Raises:
        FileNotFoundError: ``games_root`` 存在但缺 ``index.json``(不静默当成空注册表)。
        ValueError: ``index.json`` 的 ``schema`` 不认识,或声明项缺 ``id``/``entry``、
            入口写法非法。
        TypeError: 入口对象缺必需方法,或已声明的可选能力类型错误。
        AttributeError: 入口 ``"module:attr"`` 的属性不存在。
        ModuleNotFoundError: 入口模块导入失败。

    复杂度:
        时间 O(游戏数 × 方法数),空间 O(游戏数)(模块对象由 ``sys.modules`` 缓存)。
    """
    root = Path(games_root)
    entries: dict[str, str] = {}
    if root.is_dir():
        doc = _read_index(root)
        entries = {item["id"]: item["entry"] for item in doc.get("games", [])}
    elif plugins is None:
        return {}
    if plugins is not None:
        for plugin in plugins.plugins():
            entries[plugin.id] = plugin.manifest.entry
    modules: dict[str, GameModule] = {}
    for game_id, entry in entries.items():
        modules[game_id] = _load_entry(entry, root)
    return modules


def load_update_providers(
    games_root: Path,
    *,
    plugins: PluginManager | None = None,
) -> dict[str, UpdateProvider]:
    """载入旧注册表与插件清单声明的可选更新 provider。

    ``games_root/index.json``（当前为空挂载点，兼容旧声明）先提供旧声明；随后读取
    ``PluginManager.plugins()`` 汇总的内置插件（``games/<id>/plugin.json``）和已安装
    插件（可写的 ``plugins/<id>/plugin.json``）。插件条目覆盖相同 id 的旧声明。
    ``games_root`` 主要作为内置插件目录与旧声明入口；新增游戏不需要修改
    ``games/index.json``。

    没有 ``update`` 字段的游戏直接跳过；有字段但对象不满足契约时抛
    ``TypeError``，不静默降级成「不支持更新」。插件清单对该 id 生效时，以插件
    是否声明 ``update`` 为准。

    Args:
        games_root: ``games/`` 目录，主要作为内置插件目录和旧 ``index.json`` 声明入口。
        plugins: 可选的插件管理器；汇总内置与已安装插件。

    Returns:
        dict[str, UpdateProvider]: ``游戏 id -> provider``。

    Raises:
        FileNotFoundError: ``games_root`` 存在但缺 ``index.json``。
        ValueError: ``index.json`` 的 ``schema`` 不认识，或入口写法非法。
        TypeError: provider 缺字段或字段类型不符。
        AttributeError: 入口 ``"module:attr"`` 的属性不存在。
        ModuleNotFoundError: 入口模块导入失败。
    """
    root = Path(games_root)
    entries: dict[str, str] = {}
    if root.is_dir():
        doc = _read_index(root)
        for item in doc.get("games", []):
            update_entry = item.get("update")
            if update_entry:
                entries[item["id"]] = str(update_entry)
    elif plugins is None:
        return {}
    if plugins is not None:
        for plugin in plugins.plugins():
            if plugin.manifest.update is None:
                entries.pop(plugin.id, None)
            else:
                entries[plugin.id] = plugin.manifest.update
    providers: dict[str, UpdateProvider] = {}
    for game_id, entry in entries.items():
        providers[game_id] = _load_update_provider(entry, root)
    return providers


def _read_index(root: Path) -> dict:
    """读取并校验 ``games/index.json`` 的 schema。"""
    doc = json.loads((root / "index.json").read_text(encoding="utf-8"))
    schema = doc.get("schema")
    if schema != SCHEMA:
        raise ValueError(f"games/index.json 的 schema 不支持: {schema!r}(期望 {SCHEMA})")
    return doc


def _load_entry(entry: str, games_root: Path) -> GameModule:
    """按 ``"module:attr"`` 载入入口对象,校验必选方法与可选能力类型。

    Args:
        entry: 形如 ``"games.tskx.module:MODULE"`` 的入口字符串。
        games_root: ``games/`` 目录;其父目录(仓库根)若不在 ``sys.path`` 中会临时补入,
            载入完成后还原(子模块导入经父包 ``__path__`` 解析,不依赖该临时项)。

    Returns:
        GameModule: 入口对象(方法齐备)。

    Raises:
        ValueError: ``entry`` 不是 ``"module:attr"`` 形态。
        TypeError: 入口对象缺必需方法,或已声明的可选能力类型错误。
        AttributeError: 入口属性不存在。
        ModuleNotFoundError: 入口模块导入失败。

    复杂度:
        时间 O(方法数 + 导入耗时),空间 O(1)。
    """
    obj = _import_entry(entry, games_root)
    missing = [name for name in REQUIRED_METHODS if not callable(getattr(obj, name, None))]
    if missing:
        raise TypeError(f"{entry} 不满足 GameModule 契约:缺方法 {missing}")
    _validate_optional_capabilities(obj, entry)
    return obj


def _load_update_provider(entry: str, games_root: Path) -> UpdateProvider:
    """按 ``"module:attr"`` 载入更新 provider 并校验契约。"""
    obj = _import_entry(entry, games_root)
    _validate_update_provider(obj, entry)
    return obj


def _import_entry(entry: str, games_root: Path):
    """导入 ``"module:attr"`` 指向的对象。"""
    module_name, sep, attr = entry.partition(":")
    if not sep or not module_name or not attr:
        raise ValueError(f'入口写法非法(期望 "module:attr"): {entry!r}')
    parent = str(games_root.resolve().parent)
    added = parent not in sys.path
    if added:
        sys.path.insert(0, parent)
    try:
        module = importlib.import_module(module_name)
    finally:
        if added:
            sys.path.remove(parent)
    return getattr(module, attr)


def _validate_update_provider(obj: object, entry: str = "更新 provider") -> None:
    """校验更新 provider 的字段与类型。

    Raises:
        TypeError: 缺少字段或字段类型不符合 :class:`~core.game_update_contract.UpdateProvider`。
    """
    modes = getattr(obj, "modes", _MISSING)
    if not isinstance(modes, (tuple, list)) or not modes:
        raise TypeError(f"{entry} 的 modes 必须是非空元组或列表")
    if any(not isinstance(mode, UpdateMode) for mode in modes):
        raise TypeError(f"{entry} 的 modes 只能包含 core.game_update_contract.UpdateMode")
    if type(getattr(obj, "uses_manifest", _MISSING)) is not bool:
        raise TypeError(f"{entry} 的 uses_manifest 必须是布尔值")
    rules = getattr(obj, "manifest_rules_version", _MISSING)
    if rules is not None and (isinstance(rules, bool) or not isinstance(rules, int)):
        raise TypeError(f"{entry} 的 manifest_rules_version 必须是整数或 None")
    if not isinstance(getattr(obj, "light_payload", _MISSING), Mapping):
        raise TypeError(f"{entry} 的 light_payload 必须是映射")
    if not callable(getattr(obj, "default_manifest_cdn", None)):
        raise TypeError(f"{entry} 缺少可调用的 default_manifest_cdn")
    if not callable(getattr(obj, "check", None)):
        raise TypeError(f"{entry} 缺少可调用的 check")
