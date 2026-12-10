"""卸载一个游戏的**库产物**。

卸载清的是这座库里属于该游戏的东西,不碰库外的一草一木:

- 游戏活树 ``<game>/`` —— ``assets``、``index``、``story``、``view``、``derived``
  等全部库产物;
- 旧布局的 ``generations/<game>/`` 与 ``derived/<game>/`` —— 迁移前遗留的目录;
- ``manifest.json`` 里该游戏的指针条目。

**不清**的:游戏的模块目录(``games/<id>``)、原始素材与缓存、用户手写的
``home.json``(公告/广告/资讯是用户内容,不随卸载消失)。清掉之后卡片仍在
(它来自注册表),只是统计全部变成"不可用"。

安全边界:

- 游戏 id 必须形如 ``[A-Za-z0-9_-]+`` —— id 会拼进路径,带 ``/`` 或 ``..``
  的 id 直接拒绝(不让卸载变成任意目录删除);
- 清单缺失或清单里没有该游戏 → :class:`UninstallError`(没装的东西不"卸载",
  不留孤儿目录被误删的余地;孤儿由 :mod:`core.library.prune` 负责);
- **先摘指针,再删目录**:反过来会出现"指针指向已删索引"的窗口,那一刻库是
  破的。按本顺序,任何时刻崩溃都只留下无主目录,下次 ``prune`` 顺手清掉。
"""

import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from core.library.layout import active_game_root, active_index_path
from core.library.locks import game_collection_lock
from core.library.manifest import GENERATIONS_DIR, read_manifest, remove_game
from core.library.paths import normalize_relative
from core.library.prune import DERIVED_DIR, reclaimable_bytes

#: 允许的游戏 id 形态(拼进路径前的白名单;不含分隔符与点,天然挡住穿越)。
GAME_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

#: 卸载过程的诊断日志;删除失败只记 warning,不改变返回语义。
LOGGER = logging.getLogger("dsv.uninstall")


class UninstallError(RuntimeError):
    """卸载被拒绝:游戏 id 非法、库没有清单,或该游戏未安装。"""


@dataclass(frozen=True)
class UninstallPlan:
    """一次卸载计划(执行前用;执行后也拿它核对残留)。

    Attributes:
        game: 游戏 id。
        generation: 卸载前的当前索引版本 id(清单里没有该游戏时为 ``None``)。
        directories: 待删目录,库内相对路径(``<game>``、``generations/<game>`` 等),只含
            **确实存在**的目录;``/`` 分隔,便于直接拼进响应。
        freed_bytes: 这些目录按 inode 链接会计的真实可回收字节数。
    """

    game: str
    generation: str | None = None
    directories: list[str] = field(default_factory=list)
    freed_bytes: int = 0


def _check_game_id(game: str) -> str:
    """校验游戏 id 可以安全拼进路径。

    Args:
        game: 待校验的游戏 id。

    Returns:
        str: 原样返回的合法 id。

    Raises:
        UninstallError: 空、非字符串或含白名单外字符(含路径分隔符与 ``..``)。

    复杂度:
        时间/空间 O(id 长度)。
    """
    if not isinstance(game, str) or not GAME_ID_RE.fullmatch(game):
        raise UninstallError(f"游戏 id 不合法: {game!r}(只允许字母、数字、下划线与连字符)")
    return game


def _safe_target(root: Path, relative: str) -> Path:
    """解析卸载白名单内的相对目录，拒绝路径穿越与符号链接。"""
    try:
        safe_relative = normalize_relative(relative)
    except (TypeError, ValueError) as exc:
        raise UninstallError(f"卸载路径不安全: {relative!r}") from exc
    if safe_relative != relative:
        raise UninstallError(f"卸载路径必须使用规范 POSIX 写法: {relative!r}")
    target = root.joinpath(*safe_relative.split("/"))
    cursor = root
    for part in safe_relative.split("/"):
        cursor = cursor / part
        if cursor.is_symlink():
            raise UninstallError(f"卸载路径不能经过符号链接: {cursor}")
    try:
        target.resolve(strict=False).relative_to(root)
    except ValueError as exc:
        raise UninstallError(f"卸载路径越出资源库目录: {relative!r}") from exc
    return target


def _directory_allowlist(game: str) -> tuple[str, ...]:
    """返回活树与旧布局中属于该游戏的全部卸载根目录。"""
    return (game, f"{GENERATIONS_DIR}/{game}", f"{DERIVED_DIR}/{game}")


def plan_uninstall(library_root: str | Path, game: str) -> UninstallPlan:
    """生成卸载计划(不删任何东西)。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        UninstallPlan: 待删目录与可回收字节;目录都不存在时 ``directories`` 为空
        (清单里仍可能有该游戏的指针,执行时照样摘掉)。

    Raises:
        UninstallError: id 非法、库没有清单、或清单里没有该游戏。

    复杂度:
        时间 O(待删目录的文件数),空间 O(1)。
    """
    _check_game_id(game)
    root = Path(library_root)
    current = read_manifest(root)
    if current is None:
        raise UninstallError(f"{root} 没有 manifest.json,不是一座有内容的库;卸载无从谈起")
    item = next((entry for entry in current.games if entry.id == game), None)
    if item is None:
        raise UninstallError(f"清单里没有 {game},该游戏未安装")

    try:
        active_root = active_game_root(root, game, manifest=current)
        active_index_path(root, game, manifest=current)
    except FileNotFoundError:
        active_root = None
    except (OSError, ValueError) as exc:
        raise UninstallError(f"清单中的游戏路径不安全，拒绝卸载: {exc}") from exc
    if active_root is not None:
        expected_roots = {
            root / game,
            root / GENERATIONS_DIR / game / item.generation,
        }
        if active_root not in expected_roots:
            raise UninstallError("清单中的游戏目录不在卸载白名单，拒绝卸载")

    directories: list[str] = []
    targets: list[Path] = []
    for relative in _directory_allowlist(game):
        path = _safe_target(root, relative)
        if path.exists() and not path.is_dir():
            raise UninstallError(f"卸载目标不是目录: {path}")
        if path.is_dir():
            directories.append(relative)
            targets.append(path)
    return UninstallPlan(game, item.generation, directories, reclaimable_bytes(targets))


def apply_uninstall(library_root: str | Path, plan: UninstallPlan) -> list[str]:
    """执行卸载:**先摘清单指针,再删目录**。

    顺序是硬要求(见模块说明):先摘指针保证任何时刻都不会出现"清单指向已删
    代际"的破库状态;目录删到一半失败只留下无主目录,``prune`` 会当孤儿清掉。

    Args:
        library_root: 库根目录。
        plan: :func:`plan_uninstall` 的产出。

    Returns:
        list[str]: 实际删掉的目录(库内相对路径,顺序同 ``plan.directories``);
        删失败的目录不在其中,只记一条 ``warning`` 日志(含相对路径与异常),
        调用方可据 ``plan.directories`` 的差集报告残留。

    Raises:
        UninstallError: 计划里的 id 非法(防御性复查)。
        OSError: 清单写入失败(此时目录一个都没删,库保持原样)。

    复杂度:
        时间 O(待删目录的文件数),空间 O(1)。
    """
    _check_game_id(plan.game)
    root = Path(library_root).resolve()
    allowed = set(_directory_allowlist(plan.game))
    if len(set(plan.directories)) != len(plan.directories) or any(
        relative not in allowed for relative in plan.directories
    ):
        raise UninstallError("卸载路径不在卸载白名单，拒绝修改清单")
    targets = [_safe_target(root, relative) for relative in plan.directories]

    with game_collection_lock(root, plan.game):
        current = read_manifest(root)
        item = next(
            (entry for entry in (current.games if current else []) if entry.id == plan.game),
            None,
        )
        if item is None or item.generation != plan.generation:
            raise UninstallError("卸载计划已过期，清单未修改")
        try:
            active_root = active_game_root(root, plan.game, manifest=current)
            active_index_path(root, plan.game, manifest=current)
        except FileNotFoundError:
            active_root = None
        except (OSError, ValueError) as exc:
            raise UninstallError(f"清单中的游戏路径不安全，拒绝卸载: {exc}") from exc
        if active_root is not None and active_root not in {
            root / plan.game,
            root / GENERATIONS_DIR / plan.game / item.generation,
        }:
            raise UninstallError("清单中的游戏目录不在卸载白名单，拒绝卸载")

        # 先摘掉清单指针；写失败会抛错，此时目录尚未动。
        remove_game(root, plan.game)
        removed: list[str] = []
        for relative, target in zip(plan.directories, targets, strict=False):
            if not target.exists():
                continue
            try:
                shutil.rmtree(target)
            except OSError as exc:
                LOGGER.warning("卸载目录失败,跳过: %s (%s)", relative, exc)
                continue
            removed.append(relative)
        return removed
