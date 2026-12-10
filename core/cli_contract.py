"""插件扩展采集 CLI 的维护命令契约。

主程序只保留跨游戏通用的 ``index`` / ``collect`` / ``update`` 流程；游戏专属的
取源方式、清单构造与下载前置条件由插件通过 ``cli`` 能力声明。这里只放两边共享
的返回结构，避免主程序按游戏 id 写分支。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.module import optional_capability

#: 维护命令处理器的统一签名：``(args, module, library_root)``。
IndexHandler = Callable[[Any, Any, Path], int]
CollectHandler = Callable[[Any, Any, Path], "CollectSetup"]
UpdateHandler = Callable[[Any, Any, Path], int]


@dataclass(frozen=True)
class CollectSetup:
    """插件为 ``collect`` 准备的一次性输入。

    Attributes:
        module: 已绑定本机快照或下载清单的游戏模块。
        cache_dir: bundle 缓存目录。
        cdn: bundle CDN 根；离线模式为空串。
        opener: 取包用的 opener；``None`` 时由流水线使用默认直连 opener。
        limit: 未显式传 ``--limit`` 时的缺省值。
        quality: 未显式传 ``--quality`` 时的缺省值。
        layer: 未显式传 ``--layer`` 时的缺省值。
    """

    module: Any
    cache_dir: Path
    cdn: str
    opener: Any | None
    limit: int
    quality: str
    layer: str


@dataclass(frozen=True)
class CliHandlers:
    """插件声明的维护命令处理器；未声明的命令走主程序通用流程。"""

    index: IndexHandler | None = None
    collect: CollectHandler | None = None
    update: UpdateHandler | None = None


def cli_handlers(module: Any) -> CliHandlers | None:
    """读取插件的 ``cli`` 能力；未声明时返回 ``None``。

    Args:
        module: 已注册的游戏模块。

    Returns:
        CliHandlers | None: 校验过的处理器集合。

    Raises:
        TypeError: ``cli()`` 返回值不是 :class:`CliHandlers`，或字段类型不符。
    """
    factory = optional_capability(module, "cli")
    if not callable(factory):
        return None
    handlers = factory()
    if not isinstance(handlers, CliHandlers):
        raise TypeError("游戏模块的 cli 返回值必须是 CliHandlers")
    for name in ("index", "collect", "update"):
        value = getattr(handlers, name)
        if value is not None and not callable(value):
            raise TypeError(f"游戏模块的 cli.{name} 必须是可调用对象或 None")
    return handlers
