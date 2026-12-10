"""维护类**写操作**:卸载游戏的库产物。

与 ``/api/tasks`` 那套"起后台任务"不同,卸载是**同步**完成的:它只是删目录
加改一份指针,耗时与库大小无关(几毫秒),没有进度可看、也不需要取消。同步
还有个好处——响应返回时页面刷新统计立刻能看到结果,不会出现"点了没反应"。

本模块只做两件事:

- :func:`make_uninstall_fn` —— 构造 ``game -> dict`` 的回调,交给
  :class:`~host.server.LibraryHost` 装配;``None`` 表示本实例不开放卸载;
- :func:`uninstall_game` —— 实际执行(计划 → 摘指针 → 删目录 → 汇总)。

失败一律抛 :class:`~core.library.uninstall.UninstallError` 的子类或原样上抛
``OSError``:HTTP 层据此给 4xx,不把内部异常文本透给浏览器。
"""

from collections.abc import Callable
from pathlib import Path

from core.library.uninstall import UninstallError, apply_uninstall, plan_uninstall
from host.stats import forget


def uninstall_game(library_root: str | Path, game: str) -> dict:
    """卸载一个游戏的库产物,返回可直接序列化成 JSON 的摘要。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        dict: ``{"game", "generation", "removed", "failed", "freedBytes",
        "droppedCache"}``;``removed`` / ``failed`` 是库内相对路径列表
        (``failed`` 表示计划要删但执行后仍存在的目录,通常是文件被占用);
        ``droppedCache`` 是清掉的统计缓存条目数。

    Raises:
        UninstallError: id 非法、库没有清单,或该游戏未安装。
        OSError: 清单写入失败(此时目录一个都没删)。

    复杂度:
        时间 O(待删目录的文件数 + 缓存条目数),空间 O(1)。
    """
    root = Path(library_root)
    plan = plan_uninstall(root, game)
    removed = apply_uninstall(root, plan)
    # 失败判定按"执行后是否还在",不依赖 rmtree 的返回值:删一半的目录同样算残留。
    failed = [relative for relative in plan.directories if (root / relative).exists()]
    return {
        "game": plan.game,
        "generation": plan.generation,
        "removed": removed,
        "failed": failed,
        "freedBytes": plan.freed_bytes,
        # 统计缓存里属于这个游戏的条目一并丢掉:首页下一次请求就重算。
        "droppedCache": forget(root, plan.game),
    }


def make_uninstall_fn(library_root: str | Path) -> Callable[[str], dict]:
    """构造 ``game -> dict`` 的卸载回调(主服务 ``/api/games/<id>/uninstall`` 用)。

    Args:
        library_root: 库根目录(回调每次调用时按当前磁盘状态重新读清单)。

    Returns:
        Callable[[str], dict]: 卸载回调,返回 :func:`uninstall_game` 的摘要。

    复杂度:
        构造 O(1);每次调用同 :func:`uninstall_game`。
    """
    root = Path(library_root)

    def uninstall_fn(game: str) -> dict:
        """卸载 ``game`` 并返回摘要。

        Args:
            game: 游戏 id(HTTP 层已校验过属于已注册游戏)。

        Returns:
            dict: 见 :func:`uninstall_game`。

        复杂度:
            同 :func:`uninstall_game`。
        """
        return uninstall_game(root, game)

    return uninstall_fn


__all__ = ["UninstallError", "make_uninstall_fn", "uninstall_game"]
