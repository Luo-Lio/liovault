"""游戏模块能力探测与模块解析。"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from core.registry import load_game_modules


def _supports_keyword(function: Any, name: str) -> bool:
    """判断可调用对象是否显式接受某个关键字参数。

    派生钩子是可选能力，旧插件只实现 ``build_derived(index, root)``；只有签名
    里出现参数或 ``**kwargs`` 时才传新参数，避免把实现内部的 ``TypeError``
    误当成「不支持」。

    Args:
        function: 待检查的可调用对象。
        name: 关键字参数名。

    Returns:
        bool: 接受该参数时为真。
    """
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _resolve_module(game_id: str, injected: Any | None) -> Any | None:
    """优先使用显式注入的游戏模块，否则从正式注册表读取。

    Args:
        game_id: 游戏 id。
        injected: 本地验收或测试显式注入的模块；``None`` 表示走正式注册表。

    Returns:
        Any | None: 游戏模块；未注册且未注入时为 ``None``。

    Raises:
        ValueError: 注入模块声明了不同的 ``GAME_ID``。

    复杂度:
        时间 O(游戏数 × 方法数)，空间 O(游戏数)。
    """
    if injected is not None:
        declared_game = getattr(injected, "GAME_ID", game_id)
        if declared_game != game_id:
            raise ValueError(f"注入模块 GAME_ID={declared_game!r} 与 game_id={game_id!r} 不一致")
        return injected
    return load_game_modules(Path(__file__).resolve().parents[1] / "games").get(game_id)
