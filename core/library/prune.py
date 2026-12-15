"""库产物回收(含派生目录)。

活树布局回收的是**未被保留索引引用的内容寻址资产**:默认保留当前索引与最近
3 个旧索引(``keep`` 可调,``0`` 表示只保留当前索引),删除更旧的
``<game>/index/gNNNN.json`` 及只被它们引用的 ``<game>/assets/**``。释放字节按
inode 链接会计:仍被保留索引引用的文件不计入。

旧布局继续按代际目录清理,共用同一套保留策略:

- ``generations/<game>/gNNNN`` —— 代际本体;
- ``derived/<game>/gNNNN`` —— 该代际的派生文档;
- ``derived/<game>/view/gNNNN`` —— 该代际的观看层拆分索引。

旧布局里代际本体已经不存在的派生目录(孤儿)一并列为待删 —— 没人会再读它,
留着只占空间。``derived/<game>`` 下的非代际条目原样保留。

**当前索引永远受保护**:当前索引与游戏活树里的资产不进待删集合,即使游戏目录
被手工动过。两种布局都默认 dry-run,真正删除要显式 ``apply``。
"""

import json
import logging
import os
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from core.library.layout import active_game_root, active_index_path
from core.library.locks import game_collection_lock
from core.library.manifest import read_manifest
from core.library.paths import normalize_relative, size_table_key
from core.library.presentation import summarize_failures
from core.library.schema import GenerationIndex
from core.library.verify import verify_generation

#: 代际目录名(与 ``manifest`` 的编号规则一致:``g`` + 至少四位数字)。
GENERATION_DIR_RE = re.compile(r"^g\d+$")

#: 清理过程的诊断日志;删除失败只记 warning,不改变返回语义。
LOGGER = logging.getLogger("dsv.prune")

#: 缺省保留的旧代际个数(不含激活代际)。
DEFAULT_KEEP = 3

#: 库根下的派生目录名与观看层拆分索引的子目录名。
DERIVED_DIR = "derived"
DERIVED_VIEW_DIR = "view"


@dataclass(frozen=True)
class PrunePlan:
    """一次清理计划(或执行结果)。

    Attributes:
        game: 游戏 id。
        active: 激活代际 id;库没有该游戏的激活代际时为 ``None``(此时不清理)。
        keep: 计划采用的保留个数(不含激活代际)。
        kept: 保留的代际 id(激活代际在内,编号升序)。
        remove: 待删/已删的代际 id(编号升序)。
        freed_bytes: ``remove`` 与 ``remove_derived`` 合计的真实可回收字节数
            (inode 链接会计,不是各文件 ``st_size`` 的朴素求和)。
        remove_derived: 待删/已删的派生目录,标签相对 ``derived/<game>``,
            形如 ``"g0001"`` 或 ``"view/g0001"``(按标签排序)。
    """

    game: str
    active: str | None
    keep: int
    kept: list[str] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    remove_derived: list[str] = field(default_factory=list)


class GcError(RuntimeError):
    """活树回收计划无法安全计算或执行。"""


@dataclass(frozen=True)
class GcPlan:
    """一次活树索引与内容寻址资产的回收计划。

    Attributes:
        game: 游戏 ID。
        active: 清单当前索引的代际 ID；游戏未安装时为 ``None``。
        keep_index: 当前索引之外额外保留的旧索引数。
        kept: 保留索引的代际 ID，按编号升序排列。
        indexes: 待删除索引的库根相对路径。
        assets: 待删除资产的库根相对路径。
        freed_bytes: 考虑硬链接后预计释放的唯一字节数。
    """

    game: str
    active: str | None
    keep_index: int
    kept: list[str] = field(default_factory=list)
    indexes: list[str] = field(default_factory=list)
    assets: list[str] = field(default_factory=list)
    freed_bytes: int = 0

    @property
    def keep(self) -> int:
        """兼容旧 prune 命令展示的保留数量。"""
        return self.keep_index

    @property
    def remove(self) -> list[str]:
        """兼容旧 prune 命令展示的待删版本号。"""
        return [Path(path).stem for path in self.indexes]

    @property
    def remove_derived(self) -> list[str]:
        """活树派生文件位于游戏目录内，不再单独列出目录。"""
        return []


def _generation_number(gen_id: str) -> int:
    """代际 id 的数字部分(排序用);非 ``gNNNN`` 形态排在最后。

    Args:
        gen_id: 代际 id。

    Returns:
        int: 数字;无法解析时 ``-1``。

    复杂度:
        时间/空间 O(1)。
    """
    match = re.fullmatch(r"g(\d+)", gen_id)
    return int(match.group(1)) if match else -1


def reclaimable_bytes(roots: list[Path]) -> int:
    """删除这些目录后**真实**释放的字节数(按 inode 链接会计)。

    硬链接共享 inode:一个文件同时挂在旧代际与保留代际上时,删旧代际不释放
    任何空间。会计规则:对每个 inode 统计它在待删目录里出现的次数,只有
    ``st_nlink <= 出现次数``(全部链接都在待删集合里)才计入释放;链接还
    保留在别处的 inode 计 0。

    Args:
        roots: 待删目录列表。

    Returns:
        int: 真实可回收字节数;目录缺失的条目跳过。

    复杂度:
        时间 O(文件数),空间 O(唯一 inode 数)。
    """
    seen: dict[tuple[int, int], dict[str, int]] = {}
    for root in roots:
        try:
            for path in root.rglob("*"):
                if path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                inode = (stat.st_dev, stat.st_ino)
                record = seen.setdefault(inode, {"size": stat.st_size, "links": stat.st_nlink, "count": 0})
                record["count"] += 1
        except OSError:
            continue
    freed = 0
    for record in seen.values():
        if record["links"] <= record["count"]:
            freed += record["size"]
    return freed


def derived_generation_dirs(library_root: str | Path, game: str) -> dict[str, Path]:
    """列出 ``derived/<game>`` 下按代际命名的目录(标签 → 路径)。

    两种布局都认:``derived/<game>/gNNNN``(派生文档)与
    ``derived/<game>/view/gNNNN``(观看层拆分索引)。非代际条目
    (``book.json``、``summary.md`` 等)不在此列,清理时原样保留。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        dict[str, Path]: ``{"g0001": 路径, "view/g0001": 路径}``;目录不存在时为空。

    复杂度:
        时间 O(derived/<game> 的条目数),空间同阶。
    """
    found: dict[str, Path] = {}
    base = Path(library_root) / DERIVED_DIR / game
    if not base.is_dir():
        return found
    for child in base.iterdir():
        if child.is_dir() and GENERATION_DIR_RE.match(child.name):
            found[child.name] = child
    view = base / DERIVED_VIEW_DIR
    if view.is_dir():
        for child in view.iterdir():
            if child.is_dir() and GENERATION_DIR_RE.match(child.name):
                found[f"{DERIVED_VIEW_DIR}/{child.name}"] = child
    return found


def _label_generation(label: str) -> str:
    """派生目录标签 → 代际 id(``view/g0001`` → ``g0001``)。

    Args:
        label: :func:`derived_generation_dirs` 的键。

    Returns:
        str: 标签末段,即代际 id。

    复杂度:
        时间/空间 O(标签长度)。
    """
    return label.rsplit("/", 1)[-1]


def plan_prune(library_root: str | Path, game: str, keep: int = DEFAULT_KEEP) -> PrunePlan | GcPlan:
    """生成清理计划:保护激活代际,保留最近 ``keep`` 个旧代际,其余列为待删。

    派生目录跟着**代际**走:代际本体待删 → 它的 ``derived`` 目录同样待删;
    代际本体已不存在的派生目录(孤儿)也列入待删。激活代际的派生目录永不列入。

    Args:
        library_root: 库根目录。
        game: 游戏 id。
        keep: 保留的旧代际个数(不含激活代际);负值按 0 处理。

    Returns:
        PrunePlan | GcPlan: 计划(未执行任何删除)。活树库返回 ``GcPlan``，
        旧代际布局返回 ``PrunePlan``；两者都提供 ``keep``、``remove``、
        ``remove_derived`` 与 ``freed_bytes`` 供命令展示。

    复杂度:
        时间 O(代际数 + 待删目录的文件数),空间 O(代际数)。
    """
    root = Path(library_root)
    keep = max(0, int(keep))
    current = read_manifest(root)
    item = next((g for g in current.games if g.id == game), None) if current else None
    if item is not None and item.index:
        # 新清单采用活树与版本化索引；旧签名按原数字语义映射为保留旧索引数。
        return plan_gc(root, game, keep_index=keep)
    active = item.generation if item is not None else None
    base = root / "generations" / game
    ids = sorted(
        (child.name for child in base.iterdir() if child.is_dir() and GENERATION_DIR_RE.match(child.name)),
        key=_generation_number,
    ) if base.is_dir() else []
    if active is None:
        # 激活代际读不出(无清单/清单损坏):认不出"活的"就不删任何东西 —— fail-safe。
        return PrunePlan(game, active, keep, [], [], 0, [])
    others = [gen_id for gen_id in ids if gen_id != active]
    remove = others[: max(0, len(others) - keep)]
    kept = [gen_id for gen_id in ids if gen_id not in set(remove)]
    known = set(ids)
    remove_set = set(remove)
    remove_derived = sorted(
        label
        for label in derived_generation_dirs(root, game)
        # 激活代际的派生目录永不列入:即使代际本体缺失(库被手工动过),
        # 也不能把正在用的那一代派生文档删掉。
        if _label_generation(label) != active
        and (_label_generation(label) not in known or _label_generation(label) in remove_set)
    )
    roots = [base / gen_id for gen_id in remove]
    roots.extend(root / DERIVED_DIR / game / label for label in remove_derived)
    freed = reclaimable_bytes(roots)
    return PrunePlan(game, active, keep, kept, remove, freed, remove_derived)


def apply_prune(library_root: str | Path, plan: PrunePlan | GcPlan) -> list[str]:
    """执行清理计划:删 ``plan.remove_derived`` 的派生目录与 ``plan.remove`` 的代际。

    激活代际在 :func:`plan_prune` 里已受保护;本函数再挡一道 —— 计划里出现
    激活代际直接拒绝,防止上游改动破坏不变量。

    Args:
        library_root: 库根目录。
        plan: :func:`plan_prune` 的产出。

    Returns:
        list[str]: 实际删除的代际 id(编号升序)。个别目录删除失败只记一条
        ``warning`` 日志(含目标路径与异常)并跳过,不中断其余删除;删失败的
        代际不在返回值里。派生目录的删除结果同样不回传,它删不掉不影响代际
        本体的结论。

    复杂度:
        时间 O(待删目录的文件总数),空间 O(1)。
    """
    if isinstance(plan, GcPlan):
        applied = apply_gc(library_root, plan)
        return applied.remove
    if plan.active is not None and plan.active in plan.remove:
        raise RuntimeError(f"清理计划包含激活代际,拒绝执行:{plan.active}")
    base = Path(library_root) / "generations" / plan.game
    derived = Path(library_root) / DERIVED_DIR / plan.game
    # 先删派生目录:它是代际的纯派生品,先清掉,后面删代际时少一层无关判断。
    for label in plan.remove_derived:
        target = derived / label
        try:
            shutil.rmtree(target)
        except OSError as exc:
            LOGGER.warning("清理派生目录失败,跳过: %s (%s)", target, exc)
            continue
    removed: list[str] = []
    for gen_id in plan.remove:
        target = base / gen_id
        try:
            shutil.rmtree(target)
        except OSError as exc:
            LOGGER.warning("清理旧代际失败,跳过: %s (%s)", target, exc)
            continue
        removed.append(gen_id)
    return removed


def _validate_gc_game(game: str) -> str:
    """校验游戏 ID 是单段安全路径。"""
    safe_game = normalize_relative(game)
    if safe_game != game or "/" in safe_game:
        raise GcError(f"游戏 ID 不安全: {game!r}")
    return safe_game


def _assert_no_symlink_components(root: Path, target: Path) -> None:
    """确认目标路径的每个现存组成部分都不是符号链接。"""
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise GcError(f"回收路径越出库根: {target}") from exc
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise GcError(f"回收路径不能经过符号链接: {cursor}")


def _read_gc_index(path: Path, game: str, generation: str) -> GenerationIndex:
    """解析版本化索引，并校验磁盘身份与文件名一致。"""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        index = GenerationIndex.from_dict(document)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise GcError(f"索引无法读取或解析: {path} ({exc})") from exc
    if (index.game, index.generation) != (game, generation):
        raise GcError(
            f"索引身份与路径不一致: {path} 中是 {index.game}/{index.generation}"
        )
    return index


def _retained_indexes(
    root: Path,
    game: str,
    tree_root: Path,
    index_dir: Path,
    generations: list[str],
    active: str,
    keep_index: int,
    active_index: GenerationIndex | None = None,
    asset_sizes: dict[str, int] | None = None,
) -> tuple[list[str], set[str]]:
    """读取保留索引并返回保留版本与资产引用集合。

    资产引用用 ``asset_sizes``（活树 assets 的一次扫描结果）核对存在与字节数，
    不再对每个文件逐级做链接检查或 ``stat``。``asset_sizes`` 缺省时自行扫描，
    保持独立调用方原有的 fail-closed 行为。
    """
    if asset_sizes is None:
        asset_sizes = _scan_asset_files(root, tree_root / "assets")
    prior = sorted(
        (generation for generation in generations if generation != active),
        key=_generation_number,
        reverse=True,
    )[:keep_index]
    kept = sorted([active, *prior], key=_generation_number)
    referenced_assets: set[str] = set()

    for generation in kept:
        index_path = index_dir / f"{generation}.json"
        _assert_no_symlink_components(root, index_path)
        if generation == active and active_index is not None:
            index = active_index
            if (index.game, index.generation) != (game, generation):
                raise GcError(
                    f"传入的活动索引身份与清单不一致: "
                    f"{(index.game, index.generation)!r} != {(game, generation)!r}"
                )
        else:
            index = _read_gc_index(index_path, game, generation)
        if generation == active:
            # 非资产路径（派生文档、观看扩展等）数量很少，仍逐条检查链接；
            # assets/ 已由 _scan_asset_files 整棵扫描，不再对二十万文件逐个解析。
            for entry in index.entries:
                for library_file in entry.files:
                    try:
                        relative = normalize_relative(library_file.path)
                    except (TypeError, ValueError) as exc:
                        raise GcError(f"活动索引含不安全文件路径: {library_file.path!r}") from exc
                    if relative.startswith("assets/"):
                        continue
                    _assert_no_symlink_components(root, tree_root / relative)
            report = verify_generation(
                root, game, active, full=False, index=index, file_sizes=asset_sizes
            )
            if not report.ok:
                raise GcError(
                    f"活动索引校验失败，拒绝回收: {summarize_failures(report.failures)}"
                )

        for entry in index.entries:
            for library_file in entry.files:
                try:
                    relative = normalize_relative(library_file.path)
                except (TypeError, ValueError) as exc:
                    raise GcError(f"保留索引含不安全文件路径: {library_file.path!r}") from exc
                if not relative.startswith("assets/"):
                    continue
                if (
                    not isinstance(library_file.bytes, int)
                    or isinstance(library_file.bytes, bool)
                    or library_file.bytes < 0
                ):
                    raise GcError(f"保留索引中的资产大小无效: {relative}")
                actual_size = asset_sizes.get(size_table_key(relative))
                if actual_size is None or actual_size != library_file.bytes:
                    raise GcError(f"保留索引引用的资产缺失或大小不符: {relative}")
                referenced_assets.add(size_table_key(relative))
    return kept, referenced_assets


def _scan_asset_files(root: Path, asset_root: Path) -> dict[str, int]:
    """一次遍历活树 assets，返回相对游戏根的路径到字节数，并拒绝符号链接。"""
    if not asset_root.exists():
        return {}
    _assert_no_symlink_components(root, asset_root)
    if not asset_root.is_dir():
        raise GcError(f"资产路径不是目录: {asset_root}")
    found: dict[str, int] = {}
    stack = [(os.fspath(asset_root), asset_root.name)]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = entry.path
                    if entry.is_symlink():
                        raise GcError(f"资产树含符号链接，拒绝回收: {path}")
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((path, f"{prefix}/{entry.name}"))
                    elif entry.is_file(follow_symlinks=False):
                        relative = f"{prefix}/{entry.name}"
                        found[size_table_key(relative)] = entry.stat(
                            follow_symlinks=False
                        ).st_size
                    else:
                        raise GcError(f"资产树含非普通文件条目: {path}")
        except OSError as exc:
            raise GcError(f"无法遍历资产目录: {directory} ({exc})") from exc
    return found


def _reclaimable_path_bytes(root: Path, relative_paths: list[str]) -> int:
    """按 inode 链接数计算计划删除后实际可释放的字节数。"""
    inodes: dict[tuple[int, int], dict[str, int]] = {}
    for relative in relative_paths:
        try:
            safe = normalize_relative(relative)
        except (TypeError, ValueError) as exc:
            raise GcError(f"回收计划含不安全路径: {relative!r}") from exc
        path = root / Path(*safe.split("/"))
        _assert_no_symlink_components(root, path)
        try:
            stat = path.stat()
        except OSError as exc:
            raise GcError(f"回收目标无法读取: {path} ({exc})") from exc
        if not path.is_file():
            raise GcError(f"回收目标不是普通文件: {path}")
        key = (stat.st_dev, stat.st_ino)
        record = inodes.setdefault(
            key, {"size": stat.st_size, "links": stat.st_nlink, "count": 0}
        )
        record["count"] += 1
    return sum(
        record["size"] for record in inodes.values()
        if record["links"] <= record["count"]
    )


def _extra_asset_references(
    extra_assets: Iterable[str] | None,
) -> set[str]:
    """把调用方给出的额外资产路径折成大小表键。

    Args:
        extra_assets: 游戏根相对路径；``None`` 表示没有额外引用。

    Returns:
        set[str]: 仅包含 ``assets/`` 下的归一化路径键。

    Raises:
        GcError: 传入的不是路径集合，或路径越界。
    """
    if extra_assets is None:
        return set()
    if isinstance(extra_assets, (str, bytes)):
        raise GcError("额外资产引用必须是路径集合，不能是单个字符串")
    try:
        raw_items = list(extra_assets)
    except TypeError as exc:
        raise GcError("额外资产引用必须是可迭代的路径集合") from exc
    references: set[str] = set()
    for raw in raw_items:
        if not isinstance(raw, str) or not raw:
            raise GcError(f"额外资产引用必须是非空字符串: {raw!r}")
        try:
            relative = normalize_relative(raw)
        except (TypeError, ValueError) as exc:
            raise GcError(f"额外资产引用含不安全路径: {raw!r}") from exc
        if not relative.startswith("assets/"):
            continue
        references.add(size_table_key(relative))
    return references


def _plan_gc_from_index_diff(
    root: Path,
    game: str,
    active: str,
    generations: list[str],
    keep_index: int,
    active_index: GenerationIndex | None,
    extra_assets: Iterable[str] | None,
    reclaim_assets: Iterable[str] | None,
) -> GcPlan:
    """不扫描资产树，按索引差集规划回收。

    只删除「被待删索引引用、且不再被任何保留索引引用」的资产。保留索引的
    资产存在性由调用方在本次任务中已完成的整代校验背书；本函数不对它们逐个
    ``stat``。不在任何索引里的孤儿资产留待显式 ``prune`` 的全量扫描清理。
    """
    index_dir = root / game / "index"
    prior = sorted(
        (generation for generation in generations if generation != active),
        key=_generation_number,
        reverse=True,
    )[:keep_index]
    kept = sorted([active, *prior], key=_generation_number)
    remove_generations = sorted(set(generations) - set(kept), key=_generation_number)
    referenced: set[str] = _extra_asset_references(extra_assets)
    reclaim = [
        normalize_relative(raw) for raw in (reclaim_assets or ())
    ]
    reclaim = [relative for relative in reclaim if relative.startswith("assets/")]
    # 没有待删代际、也没有点名可回收的资产时，没有任何候选可删；此时解析
    # 保留索引只会白读整份大索引（TSKX 单份约 187MB），直接返回空计划。
    if not remove_generations and not reclaim:
        return GcPlan(game, active, keep_index, kept, [], [], 0)
    for generation in kept:
        if generation == active and active_index is not None:
            index = active_index
            if (index.game, index.generation) != (game, generation):
                raise GcError(
                    f"传入的活动索引身份与清单不一致: "
                    f"{(index.game, index.generation)!r} != {(game, generation)!r}"
                )
        else:
            index = _read_gc_index(index_dir / f"{generation}.json", game, generation)
        for entry in index.entries:
            for library_file in entry.files:
                relative = normalize_relative(library_file.path)
                if relative.startswith("assets/"):
                    referenced.add(size_table_key(relative))

    # 键用大小写折叠后的表键比较，值保留磁盘上的原始相对路径。
    candidates: dict[str, str] = {}

    def _consider(relative: str) -> None:
        key = size_table_key(relative)
        if key not in referenced:
            candidates.setdefault(key, relative)

    for generation in remove_generations:
        try:
            index = _read_gc_index(index_dir / f"{generation}.json", game, generation)
        except GcError as exc:
            # 待删索引本身损坏不应阻断发布后的回收；索引照删，资产留给全量扫描。
            LOGGER.warning("跳过无法读取的待删索引 %s: %s", generation, exc)
            continue
        for entry in index.entries:
            for library_file in entry.files:
                relative = normalize_relative(library_file.path)
                if relative.startswith("assets/"):
                    _consider(relative)
    # 调用方点名可回收、但仍可能被保留索引引用的路径（如刚被移出 overlay 的
    # 按需素材）；仍被引用的一律不动。
    for relative in reclaim:
        _consider(relative)

    existing: list[str] = []
    for relative in sorted(candidates.values()):
        path = root / game / Path(*relative.split("/"))
        _assert_no_symlink_components(root, path)
        try:
            path.stat()
        except OSError:
            continue
        if path.is_file():
            existing.append(f"{game}/{relative}")
    indexes = [f"{game}/index/{generation}.json" for generation in remove_generations]
    freed = _reclaimable_path_bytes(root, [*indexes, *existing])
    return GcPlan(game, active, keep_index, kept, indexes, existing, freed)


def plan_gc(
    library_root: str | Path,
    game: str,
    *,
    keep_index: int = 1,
    active_index: GenerationIndex | None = None,
    asset_sizes: dict[str, int] | None = None,
    extra_assets: Iterable[str] | None = None,
    trusted_indexes: bool = False,
    reclaim_assets: Iterable[str] | None = None,
) -> GcPlan:
    """规划删除旧版本索引及其不再引用的内容寻址资产。

    规划过程只读取清单、索引和文件元数据。清单缺失或游戏未安装时返回空计划；
    活动索引、保留索引或保留资产存在疑点时抛出 ``GcError``，不生成删除项。

    Args:
        library_root: 资源库根目录。
        game: 单段游戏 ID。
        keep_index: 当前索引之外保留的旧索引数，必须是非负整数。
        active_index: 可选的已解析活动索引；采集发布后刚持有同一份索引时传入，
            免去活动索引的整份重解析。
        asset_sizes: 可选的、刚扫描得到的相对游戏根路径到字节数表（键按
            :func:`core.library.paths.size_table_key` 归一）。传入时只筛出
            ``assets/`` 项复用，跳过整棵资产树扫描。调用方必须保证扫描后资产未变。
        extra_assets: 可选的额外资产引用（游戏根相对路径）。选择性删除后仍有
            增量观看目录条目时，这些条目引用的文件不在版本化索引里，需要单独
            保护；非 ``assets/`` 路径忽略，不安全路径报错。
        trusted_indexes: 调用方刚在本次任务中整代校验过保留索引时设为真，且
            没有可复用的 ``asset_sizes``。此时按索引差集规划，只对候选删除项
            ``stat``，不扫描整棵资产树；不在任何索引里的孤儿资产留给显式
            ``prune`` 的全量扫描。默认假，保持全量扫描与逐项存在性校验。
        reclaim_assets: 可选的、调用方点名可回收的资产路径（游戏根相对）。
            仅在没有 ``asset_sizes`` 的差集模式下参与候选：仍被任一保留索引
            引用时不删。用于清理刚被移出增量观看目录、又不在任何索引里的素材。

    Returns:
        GcPlan: 库根相对的索引与资产删除清单。

    Raises:
        ValueError: 保留数不是非负整数。
        GcError: 活动布局、索引、资产或路径不安全或不完整。
    """
    safe_game = _validate_gc_game(game)
    if not isinstance(keep_index, int) or isinstance(keep_index, bool) or keep_index < 0:
        raise ValueError("keep_index 必须是非负整数")
    root = Path(library_root).resolve()
    try:
        current = read_manifest(root)
    except (OSError, ValueError, TypeError) as exc:
        raise GcError(f"资源库清单无法读取，拒绝回收: {exc}") from exc
    row = next(
        (item for item in (current.games if current else []) if item.id == safe_game), None
    )
    if row is None:
        return GcPlan(safe_game, None, keep_index)
    if not re.fullmatch(r"g\d+", row.generation):
        raise GcError(f"清单中的活动版本号无效: {row.generation!r}")
    expected_index = f"{safe_game}/index/{row.generation}.json"
    if row.path != safe_game or row.index != expected_index:
        raise GcError("当前清单不是受支持的活树版本化索引布局，拒绝回收")

    try:
        tree_root = active_game_root(root, safe_game, manifest=current)
        active_path = active_index_path(root, safe_game, manifest=current)
    except (OSError, ValueError) as exc:
        raise GcError(f"活动游戏树无法解析，拒绝回收: {exc}") from exc
    expected_tree = root / safe_game
    expected_path = expected_tree / "index" / f"{row.generation}.json"
    if tree_root != expected_tree or active_path != expected_path:
        raise GcError("活动游戏树与清单索引路径不一致，拒绝回收")
    _assert_no_symlink_components(root, tree_root)
    index_dir = tree_root / "index"
    _assert_no_symlink_components(root, index_dir)
    if not index_dir.is_dir():
        raise GcError(f"版本化索引目录不存在: {index_dir}")

    generations: list[str] = []
    for child in index_dir.iterdir():
        match = re.fullmatch(r"(g\d+)\.json", child.name)
        if not match:
            continue
        if child.is_symlink() or not child.is_file():
            raise GcError(f"版本化索引条目不是普通文件: {child}")
        generations.append(match.group(1))
    if row.generation not in generations:
        raise GcError(f"清单指向的活动索引不存在: {expected_path}")

    if asset_sizes is None and trusted_indexes:
        return _plan_gc_from_index_diff(
            root,
            safe_game,
            row.generation,
            generations,
            keep_index,
            active_index,
            extra_assets,
            reclaim_assets,
        )
    if asset_sizes is None:
        asset_sizes = _scan_asset_files(root, tree_root / "assets")
    else:
        asset_sizes = {
            size_table_key(relative): size
            for relative, size in asset_sizes.items()
            if size_table_key(relative).startswith("assets/")
        }
    kept, referenced_assets = _retained_indexes(
        root,
        safe_game,
        tree_root,
        index_dir,
        generations,
        row.generation,
        keep_index,
        active_index=active_index,
        asset_sizes=asset_sizes,
    )
    referenced_assets.update(_extra_asset_references(extra_assets))
    remove_generations = sorted(
        set(generations) - set(kept), key=_generation_number
    )
    indexes = [f"{safe_game}/index/{generation}.json" for generation in remove_generations]
    assets = sorted(
        f"{safe_game}/{relative}"
        for relative in set(asset_sizes) - referenced_assets
    )
    freed_bytes = _reclaimable_path_bytes(root, [*indexes, *assets])
    return GcPlan(
        safe_game, row.generation, keep_index, kept, indexes, assets, freed_bytes
    )


def _apply_gc_locked(
    library_root: str | Path,
    plan: GcPlan,
    active_index: GenerationIndex | None = None,
    *,
    trusted: bool = False,
) -> GcPlan:
    """在游戏写锁内执行回收；``trusted`` 为真时信任调用方刚算出的计划。"""
    root = Path(library_root).resolve()
    if not plan.indexes and not plan.assets:
        return plan
    if trusted:
        # 采集主流程全程持有游戏写锁，plan 与 apply 之间没有其他写入者。
        # 只做结构边界校验，避免伪造或越界的计划删到别的游戏。
        index_prefix = f"{plan.game}/index/"
        asset_prefix = f"{plan.game}/assets/"
        for relative in plan.indexes:
            if not relative.startswith(index_prefix) or not re.fullmatch(
                r"g\d+\.json", relative[len(index_prefix):]
            ):
                raise GcError(f"回收计划含越界索引路径: {relative!r}")
        for relative in plan.assets:
            if not relative.startswith(asset_prefix):
                raise GcError(f"回收计划含越界资产路径: {relative!r}")
        if plan.active and f"{index_prefix}{plan.active}.json" in plan.indexes:
            raise GcError("回收计划包含活动索引，拒绝执行")
        fresh = plan
    else:
        fresh = plan_gc(
            root,
            plan.game,
            keep_index=plan.keep_index,
            active_index=active_index,
        )
        if (
            plan.active != fresh.active
            or plan.kept != fresh.kept
            or plan.indexes != fresh.indexes
            or plan.assets != fresh.assets
            or plan.freed_bytes != fresh.freed_bytes
        ):
            raise GcError("计划已过期或被修改，拒绝执行")

    # 先摘除不再保留的索引；此后即使进程中断，仍保留的索引不会引用待删资产。
    for relative in fresh.indexes:
        path = root / Path(*relative.split("/"))
        _assert_no_symlink_components(root, path)
        if path.is_symlink() or not path.is_file():
            raise GcError(f"索引回收目标已变化: {path}")
        path.unlink()
    for relative in fresh.assets:
        path = root / Path(*relative.split("/"))
        _assert_no_symlink_components(root, path)
        if path.is_symlink() or not path.is_file():
            raise GcError(f"资产回收目标已变化: {path}")
        path.unlink()

    if fresh.indexes or fresh.assets:
        os.utime(root / plan.game, None)
    return fresh


def apply_gc(
    library_root: str | Path,
    plan: GcPlan,
    *,
    lock_held: bool = False,
    active_index: GenerationIndex | None = None,
    trusted: bool = False,
) -> GcPlan:
    """执行活树回收；过期或被修改的计划在删除前拒绝。

    Args:
        library_root: 资源库根目录。
        plan: ``plan_gc`` 返回的计划。
        lock_held: 调用方已持有同一游戏的写锁时设为真。
        active_index: 可选的活动索引；锁内重核计划时复用，避免再次整份解析。
        trusted: 调用方在持有同一把写锁期间刚生成该计划时设为真，跳过整份重算；
            仍会校验索引与资产路径都属于本游戏，并拒绝包含活动索引的计划。

    Returns:
        GcPlan: 已执行的计划；任一删除失败会抛出 ``OSError``，不回滚清单或资产。

    Raises:
        GcError: 计划不安全、过期或活动内容校验失败。
        OSError: 删除或统计缓存失效所需的目录更新时间失败。
    """
    if not isinstance(plan, GcPlan):
        raise TypeError("apply_gc 需要 GcPlan")
    safe_game = _validate_gc_game(plan.game)
    if safe_game != plan.game:
        raise GcError("回收计划中的游戏 ID 已变化")
    if lock_held:
        return _apply_gc_locked(
            library_root, plan, active_index=active_index, trusted=trusted
        )
    with game_collection_lock(library_root, safe_game):
        return _apply_gc_locked(
            library_root, plan, active_index=active_index, trusted=trusted
        )
