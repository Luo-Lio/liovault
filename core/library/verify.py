"""游戏树完整性校验(存在 / 字节数 / 可选 SHA-256 / 依赖闭包)。

- :class:`VerifyReport` —— 统一口径的四字段报告(任务 4/9/10 一律用这一版):
  ``ok`` / ``checked`` / ``failures`` / ``warnings``;
- :func:`verify_generation` —— 按清单指针或显式版本校验已发布游戏树;
- :func:`verify_tree` —— 对活树或旧代际树校验,支持快速与全量口径;
- :func:`verify_index_tree` —— 保留旧接口,始终执行全量校验。

**两类校验的深度不同**:

- 快速校验只核对文件存在与字节数,不读取资源内容;
- 全量校验在快速检查上增加 SHA-256;
- 暂存校验(``verify_staging``)只覆盖**物理完整性** —— 文件存在、字节数、SHA-256,
  以及 ``complete=True`` 的条目必须至少有一个文件;依赖闭包**不在**此处判定
  (采集流程在写入暂存前已按依赖闭包算好 ``complete``;测试要求
  ``complete=True`` + 依赖未解析时暂存仍可通过,以便把"不可播"如实写进已发布代际);
- 已发布代际校验(``verify_generation``)在此之上再加**依赖闭包**:``complete=True``
  的 ``depends_on`` 必须能在该代际 index 中解析,否则失败;``complete=False`` 的
  缺失依赖只进 ``warnings``(文案含「不可播」)。

失败语义:**``failures`` 里每一条都令 ``ok=False``**;``warnings`` 只报告、不影响
``ok`` —— ``complete=False`` 的条目(缺依赖 / 零文件)属「不可播」,是允许的状态,
必须出现在报告里但不得阻止激活。
"""

import contextlib
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from core.library import paths
from core.library.layout import active_game_root, active_index_path
from core.library.manifest import GENERATIONS_DIR, INDEX_NAME, read_manifest
from core.library.paths import normalize_relative
from core.library.schema import SCHEMA, GenerationIndex, IndexEntry


@dataclass
class VerifyReport:
    """一次校验的结果(四字段,顺序固定)。

    Attributes:
        ok: 是否全部通过(**只有 ``failures`` 为空才为 ``True``**)。
        checked: 已完成存在与字节数核对的文件数;全量口径还会计算 SHA-256。
        failures: 令 ``ok=False`` 的问题清单。
        warnings: 只报告、不影响 ``ok`` 的提示(如 ``complete=False`` 的条目「不可播」)。
    """

    ok: bool
    checked: int
    failures: list[str]
    warnings: list[str]


def _check_files(
    root: Path,
    entry: IndexEntry,
    report: VerifyReport,
    *,
    full: bool,
    file_sizes: dict[str, int] | None = None,
) -> None:
    """核对单个条目的文件路径、存在状态、字节数,并按需计算 SHA-256。

    路径先经 :func:`core.library.paths.normalize_relative` 规范化校验,因此被篡改的
    ``index.json`` 无法借 ``..``/绝对路径把校验读操作引出代际根。

    Args:
        root: 代际根目录(文件路径相对它解析)。
        entry: 待核对的条目。
        report: 就地累加的校验报告(``checked``/``failures``)。
        full: 是否读取文件内容并核对 SHA-256。
        file_sizes: 可选的、刚扫描得到的相对路径到字节数表（键按
            :func:`core.library.paths.size_table_key` 归一）。命中时直接比较，
            省掉一次 ``stat``；未命中时回落到磁盘检查，不把「不在表里」当成缺文件。

    Returns:
        None

    复杂度:
        快速口径时间 O(条目文件数),空间 O(1);全量口径时间 O(文件总字节数),
        空间 O(单文件大小)。
    """
    for lib_file in entry.files:
        try:
            relpath = paths.normalize_relative(lib_file.path)
        except paths.UnsafePath as exc:
            report.failures.append(f"非法路径:条目 {entry.key} 的 {lib_file.path!r} —— {exc}")
            continue
        target = root / relpath
        size_key = paths.size_table_key(relpath)
        if not full:
            if file_sizes is not None and size_key in file_sizes:
                report.checked += 1
                actual_size = file_sizes[size_key]
                if actual_size != lib_file.bytes:
                    report.failures.append(
                        f"字节数不符:条目 {entry.key} -> {lib_file.path}"
                        f"(记录 {lib_file.bytes},实际 {actual_size})"
                    )
                continue
            # 一次 stat 同时取类型与字节数；``is_file() + stat()`` 会对每个文件
            # 走两遍系统调用，二十三万文件下就是十几秒。
            try:
                info = os.stat(target, follow_symlinks=False)
            except OSError:
                report.failures.append(f"缺文件:条目 {entry.key} -> {lib_file.path}")
                continue
            if not stat.S_ISREG(info.st_mode):
                label = "符号链接" if stat.S_ISLNK(info.st_mode) else "非普通文件"
                report.failures.append(
                    f"{label}:条目 {entry.key} -> {lib_file.path}"
                )
                continue
            report.checked += 1
            actual_size = info.st_size
            if actual_size != lib_file.bytes:
                report.failures.append(
                    f"字节数不符:条目 {entry.key} -> {lib_file.path}"
                    f"(记录 {lib_file.bytes},实际 {actual_size})"
                )
            continue
        try:
            data = target.read_bytes()
        except OSError:
            report.failures.append(f"缺文件:条目 {entry.key} -> {lib_file.path}")
            continue
        report.checked += 1
        actual_size = len(data)
        if actual_size != lib_file.bytes:
            report.failures.append(
                f"字节数不符:条目 {entry.key} -> {lib_file.path}"
                f"(记录 {lib_file.bytes},实际 {actual_size})"
            )
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != lib_file.sha256:
            report.failures.append(
                f"SHA-256 不符:条目 {entry.key} -> {lib_file.path}"
                f"(记录 {lib_file.sha256},实际 {digest})"
            )


def _check_entry_state(
    entry: IndexEntry, keys: set[str], report: VerifyReport, *, check_dependencies: bool
) -> None:
    """核对条目的「可播性」声明与依赖闭包。

    规则:

    - ``complete=True`` 但**没有任何文件** → ``failures``(不得宣称可播);
    - ``complete=False`` 的零文件 → ``warnings``(文案含「不可播」),不影响 ``ok``;
    - ``complete=False`` 且 ``closure_issues`` 非空 → ``warnings`` 带出每个未决项;
    - ``check_dependencies=True`` 时追加依赖闭包判定(仅已发布代际走这条):
      ``complete=True`` 且 ``depends_on`` 中存在**该代际 index 解析不出**的键 →
      ``failures``;``complete=False`` 的缺失依赖 → ``warnings``。

    Args:
        entry: 待核对的条目。
        keys: 该代际 index 中全部条目的 ``key`` 集合(依赖解析域)。
        report: 就地累加的校验报告。
        check_dependencies: 是否判定依赖闭包(暂存校验传 ``False``)。

    Returns:
        None

    复杂度:
        时间 O(len(entry.files) + len(entry.depends_on)),空间同阶。
    """
    if not entry.files:
        if entry.complete:
            report.failures.append(f"无文件:条目 {entry.key} 声明 complete=true 却没有任何文件")
        else:
            report.warnings.append(f"不可播:条目 {entry.key} 没有任何文件(complete=false)")
    if not check_dependencies:
        return
    if not entry.complete and entry.closure_issues:
        report.warnings.append(
            f"不可播:条目 {entry.key} 闭包未决:{';'.join(entry.closure_issues)}"
        )
    missing = [key for key in entry.depends_on if key not in keys]
    if not missing:
        return
    if entry.complete:
        report.failures.append(f"依赖缺失:条目 {entry.key} 声明 complete=true,但 {missing} 不在本代际")
    else:
        report.warnings.append(f"不可播:条目 {entry.key} 依赖缺失 {missing}(complete=false)")


def _verify_tree_at(
    root: Path,
    index_path: Path,
    game: str,
    generation: str,
    *,
    full: bool,
    check_dependencies: bool,
    index: GenerationIndex | None = None,
    file_sizes: dict[str, int] | None = None,
) -> VerifyReport:
    """按显式索引路径校验一棵树。

    Args:
        root: 游戏树根目录,索引文件路径相对它解析资源。
        index_path: 当前版本索引的实际路径。
        game: 期望的游戏 id。
        generation: 期望的版本 id。
        full: 是否核对文件 SHA-256。
        check_dependencies: 是否检查条目依赖闭包。
        index: 可选的已解析索引;调用方刚在内存里持有同一份索引时传入,跳过重解析。
        file_sizes: 可选的、刚扫描得到的相对路径到字节数表;只在快速口径使用。

    Returns:
        VerifyReport: 文件与索引校验结果。

    复杂度:
        快速口径时间 O(index 大小 + 文件数);全量口径时间再加文件总字节数。
    """
    report = VerifyReport(ok=False, checked=0, failures=[], warnings=[])
    if not index_path.is_file():
        report.failures.append(f"缺 index.json:{index_path}")
        return report
    if index is None:
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            report.failures.append(f"index.json 无法解析:{index_path}({exc})")
            return report
        try:
            index = GenerationIndex.from_dict(raw)
        except (ValueError, TypeError, KeyError) as exc:
            report.failures.append(f"index.json 字段不合法:{index_path}({exc})")
            return report
    identity = (index.schema, index.game, index.generation)
    if identity != (SCHEMA, game, generation):
        report.failures.append(
            f"index.json 身份不一致:{identity!r} != {(SCHEMA, game, generation)!r}({index_path})"
        )
        return report
    keys: set[str] = set()
    for entry in index.entries:
        if entry.key in keys:
            report.failures.append(f"索引 key 重复: {entry.key!r}")
        keys.add(entry.key)
    for entry in index.entries:
        _check_files(root, entry, report, full=full, file_sizes=file_sizes)
        _check_entry_state(entry, keys, report, check_dependencies=check_dependencies)
    report.ok = not report.failures
    return report


def verify_tree(
    root: str | Path,
    game: str,
    generation: str,
    *,
    full: bool,
    check_dependencies: bool = True,
    index: GenerationIndex | None = None,
) -> VerifyReport:
    """校验活树或旧代际树中的索引与资源文件。

    活树优先读取 ``index/<generation>.json``;没有版本化索引目录时回退到旧的
    ``index.json``。快速口径只调用文件元数据接口,不读取资源内容。

    Args:
        root: 游戏树根目录或旧代际目录。
        game: 期望的游戏 id。
        generation: 期望的代际 id。
        full: 是否逐字节核对资源 SHA-256。
        check_dependencies: 是否判定依赖闭包。
        index: 可选的已解析索引;调用方刚在内存里持有同一份内容时传入,
            跳过对版本化索引的重新解析。

    Returns:
        VerifyReport: 四字段报告;``ok`` 仅当 ``failures`` 为空。

    复杂度:
        快速口径时间 O(index 大小 + 文件数),空间 O(index 大小);全量口径再加文件总
        字节数与单文件大小空间。
    """
    tree_root = Path(root)
    try:
        safe_generation = normalize_relative(generation)
        if "/" in safe_generation:
            raise ValueError("版本标识必须是安全的单段路径")
    except ValueError as exc:
        return VerifyReport(ok=False, checked=0, failures=[str(exc)], warnings=[])
    versioned_index = tree_root / "index" / f"{safe_generation}.json"
    index_path = (
        versioned_index
        if versioned_index.is_file() or (tree_root / "index").is_dir()
        else tree_root / INDEX_NAME
    )
    if index is not None and (index.game, index.generation) != (game, safe_generation):
        index = None
    return _verify_tree_at(
        tree_root,
        index_path,
        game,
        generation,
        full=full,
        check_dependencies=check_dependencies,
        index=index,
    )


def check_index_dependencies(index: GenerationIndex) -> VerifyReport:
    """只判定索引内部的依赖闭包与可播性声明,不访问任何文件。

    用于已通过物理完整性校验之后的复核:删除、合并等流程已经持有内存索引,
    不必再为依赖检查重新遍历整棵树、重解析一遍索引。

    Args:
        index: 待检查的索引。

    Returns:
        VerifyReport: ``checked`` 为 0;``failures`` 与 ``warnings`` 口径同
        :func:`verify_generation`。

    复杂度:
        时间 O(条目数 + 依赖边数),空间 O(条目数)。
    """
    report = VerifyReport(ok=False, checked=0, failures=[], warnings=[])
    keys = {entry.key for entry in index.entries}
    for entry in index.entries:
        _check_entry_state(entry, keys, report, check_dependencies=True)
    report.ok = not report.failures
    return report


def verify_index_tree(
    root: Path, game: str, generation: str, *, check_dependencies: bool = True
) -> VerifyReport:
    """兼容旧调用方,对含 ``index.json`` 的目录根执行全量校验。

    Args:
        root: 含 ``index.json`` 的树根目录。
        game: 期望的游戏 id。
        generation: 期望的版本 id。
        check_dependencies: 是否判定依赖闭包。

    Returns:
        VerifyReport: 四字段报告;``ok`` 仅当 ``failures`` 为空。

    复杂度:
        时间 O(index 大小 + 全部文件字节数),空间 O(单文件大小)。
    """
    tree_root = Path(root)
    return _verify_tree_at(
        tree_root,
        tree_root / INDEX_NAME,
        game,
        generation,
        full=True,
        check_dependencies=check_dependencies,
    )


def verify_generation(
    root: str | Path,
    game: str,
    generation: str | None = None,
    *,
    full: bool = False,
    index: GenerationIndex | None = None,
    file_sizes: dict[str, int] | None = None,
) -> VerifyReport:
    """校验清单当前版本或指定版本的已发布游戏树。

    Args:
        root: 库根目录。
        game: 游戏 id。
        generation: 可选版本 id;省略时读取清单当前版本。
        full: 是否逐字节核对资源 SHA-256,默认只核对存在与字节数。
        index: 可选的已解析索引;只在它与目标代际一致时复用,避免重解析大索引。
        file_sizes: 可选的、刚扫描得到的相对路径到字节数表;快速口径命中时直接比较。

    Returns:
        VerifyReport: 四字段报告;游戏树或索引缺失时记入 ``failures``。

    复杂度:
        快速口径时间 O(index 大小 + 文件数),空间 O(index 大小);全量口径再加文件
        总字节数与单文件大小空间。
    """
    library = Path(root)
    current = read_manifest(library)
    row = next((item for item in (current.games if current else []) if item.id == game), None)
    if generation is None:
        if row is None:
            return VerifyReport(
                ok=False, checked=0, failures=[f"未找到当前代际: {game}"], warnings=[]
            )
        generation = row.generation
        try:
            tree_root = active_game_root(library, game, manifest=current)
            index_path = active_index_path(library, game, manifest=current)
        except (FileNotFoundError, ValueError) as exc:
            return VerifyReport(ok=False, checked=0, failures=[str(exc)], warnings=[])
    elif row is not None and generation == row.generation:
        try:
            tree_root = active_game_root(library, game, manifest=current)
            index_path = active_index_path(library, game, manifest=current)
        except (FileNotFoundError, ValueError) as exc:
            return VerifyReport(ok=False, checked=0, failures=[str(exc)], warnings=[])
    else:
        try:
            safe_game = normalize_relative(game)
            safe_generation = normalize_relative(generation)
            if "/" in safe_game or "/" in safe_generation:
                raise ValueError("游戏 ID 与版本标识必须是安全的单段路径")
        except ValueError as exc:
            return VerifyReport(ok=False, checked=0, failures=[str(exc)], warnings=[])

        active_root = None
        if row is not None:
            with contextlib.suppress(FileNotFoundError, ValueError):
                active_root = active_game_root(library, game, manifest=current)
        versioned_index = (
            active_root / "index" / f"{safe_generation}.json"
            if active_root is not None
            else None
        )
        if versioned_index is not None and active_root is not None and versioned_index.is_file():
            tree_root = active_root
            index_path = versioned_index
        else:
            tree_root = library / GENERATIONS_DIR / safe_game / safe_generation
            index_path = tree_root / INDEX_NAME

    if not tree_root.is_dir():
        return VerifyReport(
            ok=False, checked=0, failures=[f"代际目录不存在:{tree_root}"], warnings=[]
        )
    if index is not None and (index.game, index.generation) != (game, generation):
        index = None
    return _verify_tree_at(
        tree_root,
        index_path,
        game,
        generation,
        full=full,
        check_dependencies=True,
        index=index,
        file_sizes=file_sizes,
    )
