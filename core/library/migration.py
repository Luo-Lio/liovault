"""旧版派生目录布局的安全迁移计划与执行。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.library import paths, verify
from core.library.locks import game_collection_lock
from core.library.manifest import commit, read_manifest
from core.library.paths import normalize_relative
from core.library.schema import SCHEMA, GenerationIndex

_GENERATION_NAME = re.compile(r"g\d+\Z")


@dataclass(frozen=True)
class MigrationMove:
    """一个旧派生目录到当前版本目录的迁移项。"""

    source: Path
    destination: Path
    files: int
    bytes: int


@dataclass(frozen=True)
class MigrationPlan:
    """迁移计划与总工作量。"""

    moves: list[MigrationMove]
    files_to_move: int
    bytes_to_move: int


def _tree_size(source: Path) -> tuple[int, int]:
    """统计目录中的普通文件，拒绝符号链接以避免迁移库外目标。"""
    file_count = 0
    total_bytes = 0
    for current, directories, files in os.walk(source, followlinks=False):
        current_path = Path(current)
        for name in tuple(directories):
            candidate = current_path / name
            if candidate.is_symlink():
                raise RuntimeError("派生目录含符号链接，拒绝迁移")
        for name in files:
            candidate = current_path / name
            if candidate.is_symlink():
                raise RuntimeError("派生目录含符号链接，拒绝迁移")
            stat = candidate.stat()
            if not candidate.is_file():
                raise RuntimeError("派生目录含非普通文件，拒绝迁移")
            file_count += 1
            total_bytes += stat.st_size
    return file_count, total_bytes


def _inside(root: Path, path: Path) -> bool:
    """判断路径解析后是否仍位于资源库根目录。"""
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def plan_migration(library_root: str | os.PathLike[str]) -> MigrationPlan:
    """扫描旧版派生目录，生成不修改磁盘的迁移计划。

    只处理与现存内部版本目录对应的两类旧布局：``derived/<game>/<generation>``
    和 ``derived/<game>/view/<generation>``。目标冲突会在计划阶段失败。

    Args:
        library_root: 资源库根目录。

    Returns:
        MigrationPlan: 待迁移目录、文件数和字节数。

    Raises:
        FileNotFoundError: 资源库根目录不存在。
        RuntimeError: 目标已存在、路径越界或源目录含符号链接。
    """
    root = Path(library_root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"资源库目录不存在: {root}")
    generations_root = root / "generations"
    derived_root = root / "derived"
    moves: list[MigrationMove] = []

    if generations_root.is_dir() and derived_root.is_dir():
        for game_root in sorted(generations_root.iterdir()):
            if not game_root.is_dir() or game_root.is_symlink():
                continue
            game = normalize_relative(game_root.name)
            if "/" in game:
                continue
            old_game_root = derived_root / game
            if not old_game_root.is_dir() or old_game_root.is_symlink():
                continue
            for version_root in sorted(game_root.iterdir()):
                if not version_root.is_dir() or version_root.is_symlink():
                    continue
                generation = version_root.name
                if not _GENERATION_NAME.fullmatch(generation):
                    continue
                sources = (
                    (old_game_root / generation, version_root / "derived"),
                    (old_game_root / "view" / generation, version_root / "derived" / "view"),
                )
                for source, destination in sources:
                    if not source.is_dir() or source.is_symlink():
                        continue
                    if not _inside(root, source) or not _inside(root, destination):
                        raise RuntimeError("遷移路徑越出資源庫，拒絕執行")
                    if destination.exists():
                        raise RuntimeError("目标已存在，拒绝迁移")
                    file_count, byte_count = _tree_size(source)
                    moves.append(MigrationMove(source, destination, file_count, byte_count))

    return MigrationPlan(
        moves,
        sum(move.files for move in moves),
        sum(move.bytes for move in moves),
    )


def apply_migration(
    library_root: str | os.PathLike[str], plan: MigrationPlan
) -> int:
    """执行计划中的目录重命名；失败时按逆序回滚已完成的移动。

    执行前重新扫描库并比对计划，避免 dry-run 后数据变化导致覆盖或误迁移。

    Args:
        library_root: 资源库根目录。
        plan: 由 :func:`plan_migration` 生成的计划。

    Returns:
        int: 完成的目录移动数。

    Raises:
        RuntimeError: 计划过期、目标冲突或移动失败。
        OSError: 文件系统操作失败；已移动目录会尽力回滚。
    """
    if not isinstance(plan, MigrationPlan):
        raise TypeError("plan 必须是 MigrationPlan")
    root = Path(library_root).resolve()
    fresh_plan = plan_migration(root)
    planned = [(move.source, move.destination) for move in plan.moves]
    fresh = [(move.source, move.destination) for move in fresh_plan.moves]
    if planned != fresh:
        raise RuntimeError("迁移计划已变化，请重新生成计划")

    moved: list[MigrationMove] = []
    try:
        for move in plan.moves:
            if move.destination.exists():
                raise RuntimeError("目标已存在，拒绝迁移")
            move.destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(move.source, move.destination)
            moved.append(move)
    except BaseException:
        for move in reversed(moved):
            move.source.parent.mkdir(parents=True, exist_ok=True)
            if move.source.exists():
                # 不覆盖源端异常创建的内容；保留两边供人工核查。
                continue
            os.replace(move.destination, move.source)
        raise
    return len(moved)


_FLAT_INDEX_NAME = "index.json"
_HASH_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class FlatPlan:
    """旧代际转单棵活树的只读计划与执行结果。

    Attributes:
        game: 游戏 ID。
        generation: 当前索引版本号。
        library_root: 规范化后的库根目录。
        index_source: 原始索引文件；迁移完成后指向活树索引。
        links: 目标尚不存在、待创建硬链接的 (source, destination) 列表。
        index_path: 活树版本化索引的绝对路径。
        deletes: 全量校验通过后允许删除的旧目录。
        files: 计划中待落位文件数；apply 返回值中改为实际新建数。
        bytes: 计划中待落位字节数；apply 返回值中改为实际新建字节数。
        source_pairs: 所有数据源与目标的映射，用于检测计划是否过期。
        fingerprints: 计划涉及文件的设备、inode、大小和修改时间快照。
        index_needs_copy: 目标索引是否需要写入。
        already_flat: 激活清单是否已指向本迁移器生成的活树布局。
        deleted: apply 本次实际删除的目录。

    ``frozen=True`` 保护字段赋值；列表字段仍是浅层可变对象。调用方不得修改计划内容。
    """

    game: str
    generation: str
    library_root: Path
    index_source: Path
    links: list[tuple[Path, Path]]
    index_path: Path
    deletes: list[Path]
    files: int
    bytes: int
    source_pairs: tuple[tuple[Path, Path], ...] = ()
    delete_files: tuple[Path, ...] = ()
    fingerprints: tuple[tuple[Path, int, int, int, int], ...] = ()
    index_needs_copy: bool = False
    already_flat: bool = False
    deleted: list[Path] = field(default_factory=list)


def _flat_safe_path(root: Path, candidate: Path) -> Path:
    """拒绝越出库根、经过符号链接或经过非目录的库内路径。"""
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"迁移路径越出资源库: {candidate}") from exc
    current = root
    if current.is_symlink():
        raise ValueError(f"资源库根目录不能是符号链接: {current}")
    parts = relative.parts
    for position, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            raise ValueError(f"迁移路径经过符号链接: {current}")
        if current.exists() and position < len(parts) - 1 and not current.is_dir():
            raise ValueError(f"迁移路径的父级不是目录: {current}")
    try:
        candidate.resolve(strict=False).relative_to(root)
    except (OSError, ValueError) as exc:
        raise ValueError(f"迁移路径越出资源库: {candidate}") from exc
    return candidate


def _flat_walk_root(root: Path, directory: Path) -> None:
    """校验批量遍历的起点：位于库内、是目录、且路径上没有符号链接。

    逐个文件调用 :func:`_flat_safe_path` 会为每个路径段做一次 ``resolve``，
    Windows 上等于逐文件打开句柄；tskx 四个代际合计五十多万个文件时会把
    dry-run 拖到小时级。目录结构只在起点校验一次，后续由 ``os.scandir`` 的
    ``follow_symlinks=False`` 拒绝链接和非普通文件。
    """
    try:
        directory.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"迁移路径越出资源库: {directory}") from exc
    if directory.is_symlink():
        raise ValueError(f"迁移路径是符号链接: {directory}")
    if directory.exists() and not directory.is_dir():
        raise ValueError(f"迁移路径不是目录: {directory}")


def _walk_flat_files(root: Path, directory: Path, *, optional: bool = False) -> list[Path]:
    """枚举普通文件并拒绝目录树中的符号链接和特殊文件。"""
    _flat_walk_root(root, directory)
    if not directory.exists():
        if optional:
            return []
        raise FileNotFoundError(f"迁移源目录不存在: {directory}")
    if not directory.is_dir():
        raise ValueError(f"迁移源不是目录: {directory}")

    result: list[Path] = []
    pending = [directory]
    while pending:
        current = pending.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                candidate = Path(entry.path)
                if entry.is_symlink():
                    raise ValueError(f"迁移源含符号链接: {candidate}")
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    pending.append(candidate)
                elif stat.S_ISREG(mode):
                    relative = candidate.relative_to(directory).as_posix()
                    paths.normalize_relative(relative)
                    result.append(candidate)
                else:
                    raise ValueError(f"迁移源含非普通文件或链接: {candidate}")
    return sorted(result)


def _flat_fingerprint(root: Path, path: Path) -> tuple[Path, int, int, int, int]:
    """返回常规文件的文件系统快照，用于 apply 前检查计划是否过期。

    路径都来自本模块自己的遍历或拼接，这里只做前缀、链接与类型检查，
    不再逐段 ``resolve``（原因见 :func:`_flat_walk_root`）。
    """
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"迁移路径越出资源库: {path}") from exc
    if path.is_symlink():
        raise ValueError(f"迁移路径是符号链接: {path}")
    metadata = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"迁移源不是普通文件: {path}")
    return (path, metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)


def _flat_hash(path: Path) -> str:
    """以固定大小缓冲区计算完整 SHA-256，避免将大资产一次读入内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _flat_check_path(root: Path, path: Path) -> None:
    """批量路径的廉价安全校验：只在库内，且本身不是符号链接。"""
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"迁移路径越出资源库: {path}") from exc
    if path.is_symlink():
        raise ValueError(f"迁移路径是符号链接: {path}")


def _flat_check_target(root: Path, source: Path, destination: Path) -> bool:
    """校验目标路径；已有目标必须是与源内容完全相同的普通文件。

    Returns:
        bool: 目标已存在且可安全跳过时返回 ``True``。
    """
    _flat_check_path(root, source)
    _flat_check_path(root, destination)
    source_stat = source.stat(follow_symlinks=False)
    if not stat.S_ISREG(source_stat.st_mode):
        raise ValueError(f"迁移源不是普通文件: {source}")
    if not destination.exists():
        return False
    target_stat = destination.stat(follow_symlinks=False)
    if not stat.S_ISREG(target_stat.st_mode):
        raise RuntimeError(f"迁移目标不是普通文件: {destination}")
    # 必须比较完整摘要，即使大小不同也不能依赖长度直接判定身份。
    if _flat_hash(source) != _flat_hash(destination):
        raise RuntimeError(f"目标内容冲突，拒绝覆盖: {destination}")
    return True


def _flat_collect_deletes(
    root: Path, game: str
) -> tuple[list[Path], list[Path]]:
    """收集旧代际与旧版派生目录，并扫描其内容以拒绝不安全路径。"""
    deletes: list[Path] = []
    files: list[Path] = []
    generations_root = root / "generations" / game
    _flat_safe_path(root, generations_root)
    if generations_root.exists():
        if not generations_root.is_dir():
            raise ValueError(f"旧代际路径不是目录: {generations_root}")
        for child in sorted(generations_root.iterdir()):
            _flat_safe_path(root, child)
            if not _GENERATION_NAME.fullmatch(child.name) or not child.is_dir():
                raise RuntimeError(f"旧代际目录含未识别条目，拒绝递归删除: {child}")
        files.extend(_walk_flat_files(root, generations_root))
        deletes.append(generations_root)

    derived_game_root = root / "derived" / game
    _flat_safe_path(root, derived_game_root)
    if derived_game_root.exists():
        if not derived_game_root.is_dir():
            raise ValueError(f"旧派生目录不是目录: {derived_game_root}")
        for child in sorted(derived_game_root.iterdir()):
            _flat_safe_path(root, child)
            if _GENERATION_NAME.fullmatch(child.name):
                if not child.is_dir():
                    raise RuntimeError(f"旧派生代际不是目录: {child}")
                files.extend(_walk_flat_files(root, child))
                deletes.append(child)
            elif child.name == "view":
                if not child.is_dir():
                    raise RuntimeError(f"旧观看派生路径不是目录: {child}")
                for generation_dir in sorted(child.iterdir()):
                    _flat_safe_path(root, generation_dir)
                    if _GENERATION_NAME.fullmatch(generation_dir.name):
                        if not generation_dir.is_dir():
                            raise RuntimeError(f"旧观看派生代际不是目录: {generation_dir}")
                        files.extend(_walk_flat_files(root, generation_dir))
                        deletes.append(generation_dir)

    return sorted(set(deletes)), sorted(set(files))


def _flat_source_pairs(
    root: Path,
    game: str,
    generation_root: Path,
    generation_files: list[Path],
) -> tuple[list[tuple[Path, Path]], Path]:
    """按游戏分支生成所有硬链接映射，并拒绝旧代际中的未迁移文件。"""
    index_source = generation_root / _FLAT_INDEX_NAME
    if index_source not in generation_files:
        raise RuntimeError(f"激活代际缺少普通 index.json: {index_source}")
    game_root = root / game
    old_payload = set(generation_files) - {index_source}
    handled: set[Path] = set()
    pairs: list[tuple[Path, Path]] = []

    for source in generation_files:
        relative = source.relative_to(generation_root).as_posix()
        parts = relative.split("/")
        if (parts[0] == "assets" and len(parts) > 1) or (
            game == "tskx"
            and len(parts) > 1
            and parts[0] in {"story", "view", "viewer-ext", "native-ui"}
        ):
            handled.add(source)
            pairs.append((source, game_root / Path(*parts)))

    if game == "tskx":
        stable_derived = root / "derived" / game
        _flat_safe_path(root, stable_derived)
        if stable_derived.exists() and not stable_derived.is_dir():
            raise ValueError(f"TSKX 派生源不是目录: {stable_derived}")
        for name in ("book.json", "story.json", "summary.md", "coverage.json"):
            source = stable_derived / name
            _flat_safe_path(root, source)
            if source.exists():
                mode = source.stat(follow_symlinks=False).st_mode
                if not stat.S_ISREG(mode):
                    raise ValueError(f"TSKX 派生源不是普通文件: {source}")
                pairs.append((source, game_root / "derived" / name))
        titleband = stable_derived / "titleband"
        _flat_safe_path(root, titleband)
        for source in _walk_flat_files(root, titleband, optional=True):
            relative_path = source.relative_to(titleband)
            pairs.append((source, game_root / "derived" / "titleband" / relative_path))
    else:
        old_derived = root / "derived" / game / generation_root.name
        for source in _walk_flat_files(root, old_derived, optional=True):
            relative_path = source.relative_to(old_derived)
            pairs.append((source, game_root / "derived" / relative_path))

    unhandled = sorted(old_payload - handled)
    if unhandled:
        names = [path.relative_to(generation_root).as_posix() for path in unhandled[:5]]
        raise RuntimeError(f"旧代际含未覆盖文件，拒绝删除源目录: {names}")

    destinations: dict[Path, Path] = {}
    for source, destination in pairs:
        _flat_check_path(root, source)
        _flat_check_path(root, destination)
        previous = destinations.get(destination)
        if previous is not None and previous != source:
            raise RuntimeError(f"多个迁移源指向同一目标，拒绝执行: {destination}")
        destinations[destination] = source
    return sorted(pairs, key=lambda pair: pair[1].as_posix()), index_source


def _flat_read_index(path: Path, game: str, generation: str) -> GenerationIndex:
    """读取并验证迁移索引的类型身份；不改写索引字节。"""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        index = GenerationIndex.from_dict(document)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError) as exc:
        raise RuntimeError(f"迁移索引无法读取或解析: {path}: {exc}") from exc
    if (index.schema, index.game, index.generation) != (SCHEMA, game, generation):
        raise RuntimeError(
            f"迁移索引身份不一致: {(index.schema, index.game, index.generation)!r}"
        )
    return index


def _flat_make_plan(root: Path, game: str, row, *, already_flat: bool) -> FlatPlan:
    """构造并校验旧布局或已迁移布局的计划。"""
    generation = normalize_relative(row.generation)
    if "/" in generation or not _GENERATION_NAME.fullmatch(generation):
        raise ValueError(f"清单中的版本标识不安全: {row.generation!r}")
    game_root = root / game
    expected_index_relative = f"{game}/index/{generation}.json"
    index_path = root / expected_index_relative

    if already_flat:
        declared_index = normalize_relative(row.index)
        if declared_index != expected_index_relative:
            raise ValueError(f"活树索引路径与迁移布局不符: {row.index!r}")
        _flat_safe_path(root, game_root)
        if not game_root.is_dir():
            raise RuntimeError(f"清单指向的活树目录不存在: {game_root}")
        index = _flat_read_index(index_path, game, generation)
        report = verify.verify_tree(game_root, game, generation, full=False, index=index)
        if not report.ok:
            raise RuntimeError(
                "活树快速校验失败: " + "; ".join(report.failures[:5])
            )
        del index
        deletes, delete_files = _flat_collect_deletes(root, game)
        # 待删文件只比对清单（_flat_assert_snapshot），不做逐文件指纹。
        fingerprints: tuple[tuple[Path, int, int, int, int], ...] = (
            _flat_fingerprint(root, index_path),
        )
        return FlatPlan(
            game=game,
            generation=generation,
            library_root=root,
            index_source=index_path,
            links=[],
            index_path=index_path,
            deletes=deletes,
            files=0,
            bytes=0,
            delete_files=tuple(delete_files),
            fingerprints=fingerprints,
            already_flat=True,
        )

    expected_legacy_path = f"generations/{game}/{generation}"
    if normalize_relative(row.path) != expected_legacy_path:
        raise ValueError(f"激活条目不指向旧代际目录: {row.path!r}")
    if row.index not in ("", expected_index_relative):
        raise ValueError(f"旧代际条目含非预期索引路径: {row.index!r}")

    generation_root = root / expected_legacy_path
    _flat_safe_path(root, generation_root)
    if not generation_root.is_dir():
        raise RuntimeError(f"激活代际目录不存在: {generation_root}")
    deletes, delete_files = _flat_collect_deletes(root, game)
    generation_files = [
        path for path in delete_files
        if path == generation_root or generation_root in path.parents
    ]
    # The delete snapshot covers every generation; retain the active subset for mapping.
    report = verify.verify_tree(generation_root, game, generation, full=False)
    if not report.ok:
        raise RuntimeError(
            "旧代际快速校验失败: " + "; ".join(report.failures[:5])
        )
    pairs, index_source = _flat_source_pairs(
        root, game, generation_root, generation_files
    )
    index = _flat_read_index(index_source, game, generation)
    del index

    missing_links: list[tuple[Path, Path]] = []
    source_pairs = tuple(pairs)
    for source, destination in pairs:
        if not _flat_check_target(root, source, destination):
            missing_links.append((source, destination))
    index_needs_copy = not _flat_check_target(root, index_source, index_path)

    fingerprint_paths = [path for path, _target in pairs]
    fingerprint_paths.append(index_source)
    fingerprint_paths.extend(
        destination for _source, destination in pairs if destination.exists()
    )
    if not index_needs_copy:
        fingerprint_paths.append(index_path)
    # 待删目录里的文件随后整体删除，它们的内容漂移不影响迁移结果；只比对目录
    # 与文件清单（见 _flat_assert_snapshot），避免为五十多万个待删文件做 stat。
    fingerprints = tuple(
        sorted(
            (_flat_fingerprint(root, path) for path in set(fingerprint_paths)),
            key=lambda item: item[0].as_posix(),
        )
    )
    planned_files = len(missing_links) + int(index_needs_copy)
    planned_bytes = sum(source.stat().st_size for source, _target in missing_links)
    if index_needs_copy:
        planned_bytes += index_source.stat().st_size

    return FlatPlan(
        game=game,
        generation=generation,
        library_root=root,
        index_source=index_source,
        links=missing_links,
        index_path=index_path,
        deletes=deletes,
        files=planned_files,
        bytes=planned_bytes,
        source_pairs=source_pairs,
        delete_files=tuple(delete_files),
        fingerprints=fingerprints,
        index_needs_copy=index_needs_copy,
    )


def plan_flat(root: str | os.PathLike[str], game: str) -> FlatPlan:
    """规划旧代际到游戏活树的硬链接迁移，不创建或写入任何文件。

    Args:
        root: 资源库根目录。
        game: 清单中已激活、安全且不含路径分隔符的游戏 ID。

    Returns:
        FlatPlan: 待链接文件、版本化索引位置、允许删除的旧目录及工作量。

    Raises:
        RuntimeError: 没有激活项、旧索引校验失败或目标内容冲突。
        ValueError: 游戏 ID、清单路径或文件系统路径不安全。
        FileNotFoundError: 资源库根目录不存在。
    """
    if not isinstance(game, str):
        raise ValueError("游戏 ID 必须是安全的单段路径")
    safe_game = normalize_relative(game)
    if "/" in safe_game:
        raise ValueError(f"游戏 ID 必须是安全的单段路径: {game!r}")
    library_root = Path(root).resolve()
    if not library_root.is_dir():
        raise FileNotFoundError(f"资源库目录不存在: {library_root}")
    manifest = read_manifest(library_root)
    row = next(
        (entry for entry in (manifest.games if manifest else []) if entry.id == safe_game),
        None,
    )
    if row is None:
        raise RuntimeError(f"资源库清单中没有激活条目: {safe_game}")
    declared_path = normalize_relative(row.path)
    return _flat_make_plan(
        library_root,
        safe_game,
        row,
        already_flat=(declared_path == safe_game),
    )


def _flat_plans_equal(left: FlatPlan, right: FlatPlan) -> bool:
    """比较 apply 前后计划中的路径、工作量和源文件快照。"""
    return (
        left.game == right.game
        and left.generation == right.generation
        and left.library_root == right.library_root
        and left.index_source == right.index_source
        and left.links == right.links
        and left.source_pairs == right.source_pairs
        and left.delete_files == right.delete_files
        and left.index_path == right.index_path
        and left.deletes == right.deletes
        and left.files == right.files
        and left.bytes == right.bytes
        and left.fingerprints == right.fingerprints
        and left.index_needs_copy == right.index_needs_copy
        and left.already_flat == right.already_flat
    )


def _flat_link_one(root: Path, source: Path, destination: Path) -> tuple[bool, int]:
    """原子创建一个硬链接；已存在的同内容目标保持不动。"""
    if _flat_check_target(root, source, destination):
        return False, 0
    # 先校验再建父目录：符号链接的祖先目录不能借 mkdir 把写入带出库外。
    _flat_safe_path(root, destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _flat_safe_path(root, destination)
    try:
        os.link(source, destination)
    except FileExistsError:
        if _flat_check_target(root, source, destination):
            return False, 0
        raise RuntimeError(f"目标内容冲突，拒绝覆盖: {destination}") from None
    return True, source.stat().st_size


def _flat_copy_index(root: Path, source: Path, destination: Path) -> tuple[bool, int]:
    """将索引原始字节写入临时文件，再以 os.replace 发布。"""
    if _flat_check_target(root, source, destination):
        return False, 0
    _flat_safe_path(root, destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _flat_safe_path(root, destination)
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    _flat_safe_path(root, temporary)
    try:
        with source.open("rb") as source_handle, temporary.open("xb") as temp_handle:
            shutil.copyfileobj(source_handle, temp_handle, _HASH_CHUNK_SIZE)
            temp_handle.flush()
            os.fsync(temp_handle.fileno())
        # 再次检查可避免在写临时文件期间覆盖已出现的冲突目标。
        if _flat_check_target(root, source, destination):
            return False, 0
        os.replace(temporary, destination)
        return True, destination.stat().st_size
    finally:
        temporary.unlink(missing_ok=True)


def _flat_verify(root: Path, game: str, generation: str) -> None:
    """在尚未提交清单时，对活树新索引和引用文件执行全量校验。"""
    # verify_generation 在清单提交前仍按旧 manifest.path 解析到旧代际；这里必须
    # 显式把新活树根传给 verify_tree，才能核对本次迁移的硬链接目标。
    game_root = root / game
    report = verify.verify_tree(game_root, game, generation, full=True)
    if not report.ok:
        failures = "; ".join(report.failures[:5]) or "未知校验错误"
        raise RuntimeError(f"新活树全量校验失败，旧清单与源目录均保留: {failures}")


def _flat_assert_snapshot(plan: FlatPlan) -> None:
    """提交或删除前检查源文件元数据与待删目录文件清单没有漂移。"""
    try:
        current_fingerprints = tuple(
            sorted(
                (
                    _flat_fingerprint(plan.library_root, path)
                    for path, _device, _inode, _size, _modified in plan.fingerprints
                ),
                key=lambda item: item[0].as_posix(),
            )
        )
        deletes, delete_files = _flat_collect_deletes(plan.library_root, plan.game)
    except (OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(f"迁移源在提交前发生变化: {exc}") from exc
    if current_fingerprints != plan.fingerprints:
        raise RuntimeError("迁移源文件在计划生成后发生变化，请重新生成计划")
    if deletes != plan.deletes or tuple(delete_files) != plan.delete_files:
        raise RuntimeError("待删目录内容在计划生成后发生变化，请重新生成计划")


def _flat_destination_snapshot(plan: FlatPlan) -> tuple[tuple[Path, int, int, int, int], ...]:
    """记录落位后全部目标文件的元数据，防止校验期间目标发生变化。"""
    destinations = [destination for _source, destination in plan.source_pairs]
    destinations.append(plan.index_path)
    return tuple(
        sorted(
            (
                _flat_fingerprint(plan.library_root, path)
                for path in set(destinations)
            ),
            key=lambda item: item[0].as_posix(),
        )
    )


def _flat_delete(plan: FlatPlan) -> list[Path]:
    """删除已校验计划中的旧目录；逐项记录并报告删除失败。"""
    _flat_assert_snapshot(plan)
    deleted: list[Path] = []
    failures: list[str] = []
    for directory in plan.deletes:
        try:
            _flat_safe_path(plan.library_root, directory)
            if not directory.exists():
                continue
            if not directory.is_dir():
                raise RuntimeError(f"待删路径不再是目录: {directory}")
            _walk_flat_files(plan.library_root, directory)
            shutil.rmtree(directory)
            if directory.exists() or directory.is_symlink():
                raise OSError("删除后目录仍存在")
            deleted.append(directory)
        except (OSError, RuntimeError, ValueError) as exc:
            failures.append(f"{directory}: {exc}")
    if failures:
        raise RuntimeError("旧目录删除不完整，未删除项: " + "; ".join(failures))
    return deleted


def apply_flat(
    root: str | os.PathLike[str], plan: FlatPlan, *, verify_full: bool = True
) -> FlatPlan:
    """落位资产、索引和派生文件，提交清单，并按校验结果回收旧目录。

    执行前会重新生成计划并比对源文件快照。全量校验失败时不会提交清单或删除旧
    目录；``verify_full=False`` 时仍提交清单，但始终保留全部旧目录。

    Args:
        root: 资源库根目录。
        plan: 由 :func:`plan_flat` 生成的计划。
        verify_full: 是否对新活树执行全量 SHA-256 校验。

    Returns:
        FlatPlan: 计划副本；``files`` 和 ``bytes`` 是本次实际新建数量，``deleted``
        记录实际删除的旧目录。

    Raises:
        TypeError: 计划类型不正确。
        RuntimeError: 计划过期、目标冲突、校验失败或旧目录删除不完整。
        ValueError: 路径不安全。
        OSError: 硬链接、索引写入或文件系统操作失败。
    """
    if not isinstance(plan, FlatPlan):
        raise TypeError("plan 必须是 FlatPlan")
    library_root = Path(root).resolve()
    if library_root != plan.library_root:
        raise ValueError("执行根目录与迁移计划不一致")
    lock_directory = library_root / ".locks"
    _flat_safe_path(library_root, lock_directory)
    if lock_directory.exists() and not lock_directory.is_dir():
        raise ValueError(f"迁移锁路径不是目录: {lock_directory}")

    with game_collection_lock(library_root, plan.game):
        fresh = plan_flat(library_root, plan.game)
        if not _flat_plans_equal(plan, fresh):
            raise RuntimeError("单棵活树迁移计划已变化，请重新生成计划")

        if plan.already_flat:
            if not verify_full:
                return FlatPlan(
                    **{
                        **plan.__dict__,
                        "files": 0,
                        "bytes": 0,
                        "deleted": [],
                    }
                )
            _flat_verify(library_root, plan.game, plan.generation)
            _flat_assert_snapshot(plan)
            deleted = _flat_delete(plan)
            return FlatPlan(
                **{
                    **plan.__dict__,
                    "files": 0,
                    "bytes": 0,
                    "deleted": deleted,
                }
            )

        linked_files = 0
        linked_bytes = 0
        game_root = library_root / plan.game
        for source, destination in plan.links:
            if destination.relative_to(game_root).parts[0] != "assets":
                continue
            created, size = _flat_link_one(library_root, source, destination)
            linked_files += int(created)
            linked_bytes += size

        copied, copied_bytes = _flat_copy_index(
            library_root, plan.index_source, plan.index_path
        )
        linked_files += int(copied)
        linked_bytes += copied_bytes

        for source, destination in plan.links:
            if destination.relative_to(game_root).parts[0] == "assets":
                continue
            created, size = _flat_link_one(library_root, source, destination)
            linked_files += int(created)
            linked_bytes += size

        destination_snapshot = _flat_destination_snapshot(plan)
        if verify_full:
            _flat_verify(library_root, plan.game, plan.generation)

        _flat_assert_snapshot(plan)
        if _flat_destination_snapshot(plan) != destination_snapshot:
            raise RuntimeError("活树目标在校验期间发生变化，未提交清单")
        if _flat_hash(plan.index_source) != _flat_hash(plan.index_path):
            raise RuntimeError("活树索引与旧索引字节不一致，未提交清单")
        index = _flat_read_index(plan.index_path, plan.game, plan.generation)
        commit(
            library_root,
            plan.game,
            generation=plan.generation,
            index_path=plan.index_path.relative_to(library_root).as_posix(),
            index=index,
        )

        deleted = _flat_delete(plan) if verify_full else []
        return FlatPlan(
            **{
                **plan.__dict__,
                "files": linked_files,
                "bytes": linked_bytes,
                "deleted": deleted,
            }
        )
