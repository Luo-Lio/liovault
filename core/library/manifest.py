"""``manifest.json`` 原子指针与索引版本编号。

- :func:`read_manifest` —— 读库指针;**文件不存在 → ``None``(空库)**,
  ``schema`` 不兼容 → :class:`~core.library.schema.IncompatibleLibrary`
  (两种情况必须区分,**不得**把不兼容当成空库);
- :func:`generation_id_next` —— 优先递增清单当前版本,再扫描活树索引与旧布局目录;
- :func:`write_manifest_atomic` —— ``flush`` + ``os.fsync`` 后 ``os.replace``
  (同目录同卷,命名空间原子性;不保证断电耐久性);
- :func:`activate` —— 旧布局专用:写前校验代际目录、``index.json`` 及其身份,
  然后**替换**(而非追加)该游戏的条目;
- :func:`commit` —— 校验活树中的版本化索引后,原子更新清单指针;
- :func:`remove_game` —— 摘掉某游戏的条目(卸载用),其余游戏原样保留。

``manifest.json`` 是库内唯一可变文件。``generation`` 是索引版本号,不再对应
目录;当前布局的索引位于 ``<game>/index/<generation>.json``。旧布局的
``generations/<game>/<generation>/`` 仍可读取,回滚 = 把指针切回上一版索引。
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from core.fsutil import atomic_write_json
from core.library import paths
from core.library.schema import (
    SCHEMA,
    GenerationIndex,
    IncompatibleLibrary,
    Manifest,
    ManifestGame,
)
from core.timeutil import utc_now as _utc_now

# 库根下的指针文件名与旧布局代际目录名。
MANIFEST_NAME = "manifest.json"
GENERATIONS_DIR = "generations"
INDEX_NAME = "index.json"

# 新建清单时的工具版本占位(真实版本由上层在需要时改写)。
DEFAULT_TOOL_VERSION = "0.0.1"

# 代际 id 形如 ``g0001``;取最大数字序号 +1,与位数无关。
_GENERATION_ID = re.compile(r"g(\d+)\Z")


def read_manifest(library_root: str | os.PathLike[str]) -> Manifest | None:
    """读取库指针 ``<library_root>/manifest.json``。

    Args:
        library_root: 库根目录。

    Returns:
        Manifest | None: 清单对象;文件**不存在**时返回 ``None``(空库,调用方不得崩溃)。

    Raises:
        IncompatibleLibrary: 文件存在但 ``schema`` 不是 :data:`SCHEMA`
            (含缺少 ``schema`` 字段、顶层不是对象的情况——无法确认兼容即拒绝加载)。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    path = Path(library_root) / MANIFEST_NAME
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    # fail-closed:只有确认 schema == SCHEMA 才加载,否则一律视为不兼容并要求重建。
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise IncompatibleLibrary(
            f"{path} 的 schema={data.get('schema') if isinstance(data, dict) else data!r} "
            f"与当前工具不兼容(需要 {SCHEMA});请重建资源库。"
        )
    return Manifest.from_dict(data)


def generation_id_next(root: str | os.PathLike[str], game: str) -> str:
    """返回 ``game`` 的下一个版本号。

    先递增清单中的当前编号,并跳过已占用的下一个索引路径;该字段缺失或格式不符时,
    扫描 ``<game>/index/``;活树索引也不存在编号时,最后扫描旧布局目录。

    Args:
        root: 库根目录。
        game: 游戏 id。

    Returns:
        str: 形如 ``"g0003"`` 的新版本 id(没有已有编号时为 ``"g0001"``)。

    复杂度:
        时间 O(清单大小 + 活树索引条目数 + 旧布局目录条目数),空间 O(1)。
    """
    root = Path(root)
    current = read_manifest(root)
    entry = next((item for item in (current.games if current else []) if item.id == game), None)
    match = _GENERATION_ID.fullmatch(entry.generation) if entry is not None else None
    if match:
        generation_number = int(match.group(1)) + 1
        index_dir = root / game / "index"
        # 提交清单失败后，版本化索引会作为孤儿保留。只跳过当前紧邻的已占用编号，
        # 避免覆盖不可变索引，同时不让更远的孤儿把正常编号无故推到最大值之后。
        while True:
            candidate = index_dir / f"g{generation_number:04d}.json"
            if not candidate.exists() and not candidate.is_symlink():
                return f"g{generation_number:04d}"
            generation_number += 1

    index_dir = root / game / "index"
    highest_index: int | None = None
    if index_dir.is_dir():
        for child in index_dir.iterdir():
            if not child.name.endswith(".json"):
                continue
            match = _GENERATION_ID.fullmatch(child.name[:-5])
            if match:
                generation_number = int(match.group(1))
                highest_index = (
                    generation_number
                    if highest_index is None
                    else max(highest_index, generation_number)
                )
    if highest_index is not None:
        return f"g{highest_index + 1:04d}"

    legacy_dir = root / GENERATIONS_DIR / game
    highest = 0
    if legacy_dir.is_dir():
        for child in legacy_dir.iterdir():
            match = _GENERATION_ID.fullmatch(child.name)
            # 名字被占用(无论文件还是目录)即跳过该编号,避免与既有产物撞名。
            if match:
                highest = max(highest, int(match.group(1)))
    return f"g{highest + 1:04d}"


def write_manifest_atomic(library_root: str | os.PathLike[str], m: Manifest) -> None:
    """原子改写库指针:先写同目录唯一临时文件并 ``fsync``,再 ``os.replace`` 替换。

    同目录同卷 → :func:`os.replace` 提供**命名空间原子性**(读者不会看到半份文件);
    不保证断电耐久性。失败不留半截临时文件。

    Args:
        library_root: 库根目录(必须已存在)。
        m: 要落盘的清单对象。

    Returns:
        None

    Raises:
        OSError: 目录不存在或写入/替换失败。

    复杂度:
        时间 O(清单大小),空间同阶。
    """
    root = Path(library_root)
    target = root / MANIFEST_NAME
    atomic_write_json(target, m.to_dict())


def _check_disk_index(index_path: Path, game: str, generation: str) -> None:
    """校验**磁盘** ``index.json`` 的身份与参数一致。

    Args:
        index_path: ``index.json`` 路径。
        game: 期望的游戏 id。
        generation: 期望的代际 id。

    Raises:
        ValueError: 磁盘内容的 ``schema/game/generation`` 与参数不一致。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    disk: Any = json.loads(index_path.read_text(encoding="utf-8"))
    identity = (
        disk.get("schema") if isinstance(disk, dict) else None,
        disk.get("game") if isinstance(disk, dict) else None,
        disk.get("generation") if isinstance(disk, dict) else None,
    )
    if identity != (SCHEMA, game, generation):
        raise ValueError(
            f"{index_path} 的身份 (schema, game, generation)={identity!r} "
            f"与参数 {(SCHEMA, game, generation)!r} 不一致;拒绝激活。"
        )


def commit(
    root: str | os.PathLike[str],
    game: str,
    *,
    generation: str,
    index_path: str,
    index: GenerationIndex,
    disk_index: GenerationIndex | None = None,
    metadata: bool = False,
) -> Manifest:
    """校验活树索引并原子切换清单指针。

    清单记录 ``path=game`` 与库根相对的 ``index_path``。索引身份和清单摘要默认
    以磁盘内容为准;调用方已经完整校验过磁盘索引时,可通过 ``disk_index`` 传入
    同一份内存对象,跳过整份重解析。

    Args:
        root: 库根目录。
        game: 游戏 id。
        generation: 当前版本 id。
        index_path: 版本化索引的库根相对 POSIX 路径。
        index: 对应的内存索引,仅用于身份校验。
        disk_index: 可选的已校验磁盘索引;必须与 ``index`` 内容一致。传入时跳过
            磁盘重解析,用于采集发布这类已经由 ``verify_staging`` 核对过的路径。
        metadata: 是否只有发布时目录快照、没有实际素材。写进清单条目，
            供应用列表与更新中心区分「有目录」与「素材已下载」。

    Returns:
        Manifest: 原子写入后的清单对象。

    Raises:
        FileNotFoundError: 磁盘索引不存在。
        ValueError: 路径不安全或内存/磁盘索引身份与参数不一致。
        IncompatibleLibrary: 既有清单 schema 不兼容。
        OSError: 清单写入失败。

    复杂度:
        时间 O(索引大小 + 清单大小),空间同阶。
    """
    root = Path(root)
    safe_index_path = paths.normalize_relative(index_path)
    disk_path = root.joinpath(*safe_index_path.split("/"))
    real_root = Path(os.path.realpath(root))
    real_index = Path(os.path.realpath(disk_path))
    try:
        real_index.relative_to(real_root)
    except ValueError as exc:
        raise ValueError(f"索引路径越出库根: {index_path!r}") from exc

    if (index.schema, index.game, index.generation) != (SCHEMA, game, generation):
        raise ValueError(
            f"传入索引的身份 (schema, game, generation)="
            f"{(index.schema, index.game, index.generation)!r} 与参数 "
            f"{(SCHEMA, game, generation)!r} 不一致;拒绝提交。"
        )
    if disk_index is not None:
        if (disk_index.schema, disk_index.game, disk_index.generation) != (
            SCHEMA, game, generation
        ):
            raise ValueError(
                f"磁盘索引的身份 (schema, game, generation)="
                f"{(disk_index.schema, disk_index.game, disk_index.generation)!r} 与参数 "
                f"{(SCHEMA, game, generation)!r} 不一致;拒绝提交。"
            )
        if disk_index is not index and disk_index != index:
            raise ValueError("已校验的磁盘索引与内存索引内容不一致;拒绝提交。")
        if not disk_path.is_file():
            raise FileNotFoundError(f"版本化索引不存在: {disk_path}")
        disk = disk_index
    else:
        disk = GenerationIndex.from_dict(
            json.loads(disk_path.read_text(encoding="utf-8"))
        )
        if (disk.schema, disk.game, disk.generation) != (SCHEMA, game, generation):
            raise ValueError(
                f"{disk_path} 的身份 (schema, game, generation)="
                f"{(disk.schema, disk.game, disk.generation)!r} 与参数 "
                f"{(SCHEMA, game, generation)!r} 不一致;拒绝提交。"
            )

    current = read_manifest(root)
    tool_version = current.tool_version if current is not None else DEFAULT_TOOL_VERSION
    entry = ManifestGame(
        game,
        generation,
        game,
        disk.source.asset_version,
        len(disk.entries),
        # 目录快照永远不是完整代际：只有图标这类随包文件，素材仍要按需下载。
        len(disk.entries) > 0
        and not metadata
        and all(item.complete for item in disk.entries),
        safe_index_path,
        metadata,
    )
    games = list(current.games) if current is not None else []
    for position, existing in enumerate(games):
        if existing.id == game:
            games[position] = entry
            break
    else:
        games.append(entry)

    result = Manifest(SCHEMA, tool_version, _utc_now(), games)
    write_manifest_atomic(root, result)
    return result


def activate(
    library_root: str | os.PathLike[str],
    game: str,
    generation: str,
    index: GenerationIndex,
) -> Manifest:
    """旧布局专用:把 ``game`` 的指针切到 ``generation``(**只写指针**,不建目录、不写 ``index.json``)。

    写前校验(任一不满足即拒绝,指针绝不指向名不副实的索引):

    1. 旧布局代际目录 ``generations/<game>/<generation>`` 存在;
    2. 该目录下 ``index.json`` 存在;
    3. 传入的 ``index`` 对象身份与参数一致;
    4. **磁盘** ``index.json`` 的 ``schema/game/generation`` 与参数一致。

    摘要字段(``source_asset_version`` / ``entry_count`` / ``complete``)**一律从磁盘
    ``index.json`` 重新解析后派生**:磁盘才是权威事实,发布后文件被替换/篡改时,
    内存对象可能已与磁盘不一致,用它派生会把错误状态写进指针;内存对象只用于校验身份。
    ``complete`` 要求磁盘条目**非空**且全部 ``complete``(空索引不算完整可用)。

    通过后**替换**(已存在则替换,不存在则追加,不产生重复条目)该游戏的条目,
    其余游戏的指针原样保留,并原子改写 ``manifest.json``。

    Args:
        library_root: 库根目录。
        game: 游戏 id。
        generation: 目标索引版本 id。
        index: 该索引版本的内存索引;**只用于身份校验**,清单摘要一律从磁盘派生。

    Returns:
        Manifest: 落盘后的清单对象。

    Raises:
        FileNotFoundError: 旧布局代际目录或 ``index.json`` 不存在。
        ValueError: 内存索引或磁盘索引的身份与参数不一致,或磁盘索引缺少必填字段。
        IncompatibleLibrary: 既有 ``manifest.json`` 的 schema 不兼容。

    复杂度:
        时间 O(磁盘 index 大小 + 清单大小),空间同阶。
    """
    root = Path(library_root)
    generation_dir = root / GENERATIONS_DIR / game / generation
    if not generation_dir.is_dir():
        raise FileNotFoundError(f"代际目录不存在: {generation_dir}")
    index_path = generation_dir / INDEX_NAME
    if not index_path.is_file():
        raise FileNotFoundError(f"代际缺少 {INDEX_NAME}: {index_path}")

    # 内存对象先自证身份,避免把别的代际的索引写成指针。
    if (index.schema, index.game, index.generation) != (SCHEMA, game, generation):
        raise ValueError(
            f"传入索引的身份 (schema, game, generation)="
            f"{(index.schema, index.game, index.generation)!r} 与参数 "
            f"{(SCHEMA, game, generation)!r} 不一致;拒绝激活。"
        )
    # 指针只认落盘事实:磁盘内容与参数不一致说明该代际名不副实。
    _check_disk_index(index_path, game, generation)
    # 摘要字段一律以磁盘索引为准(内存对象只用于上面的身份校验),避免把与磁盘
    # 不一致的版本/条目数/完整性状态写进指针。
    disk = GenerationIndex.from_dict(json.loads(index_path.read_text(encoding="utf-8")))

    current = read_manifest(root)
    tool_version = current.tool_version if current is not None else DEFAULT_TOOL_VERSION
    entry = ManifestGame(
        game,
        generation,
        f"{GENERATIONS_DIR}/{game}/{generation}",
        disk.source.asset_version,
        len(disk.entries),
        # 空代际不算完整可用:all([]) 恒为真,故必须先要求条目非空。
        len(disk.entries) > 0 and all(e.complete for e in disk.entries),
    )
    games = list(current.games) if current is not None else []
    for position, existing in enumerate(games):
        if existing.id == game:
            games[position] = entry  # 替换,保持位置,不追加重复条目
            break
    else:
        games.append(entry)

    m = Manifest(SCHEMA, tool_version, _utc_now(), games)
    write_manifest_atomic(root, m)
    return m


def remove_game(library_root: str | os.PathLike[str], game: str) -> Manifest:
    """从清单里摘掉 ``game`` 的条目(卸载游戏用),其余游戏原样保留。

    **只动清单,不碰磁盘上的游戏目录**:删除数据由调用方负责,且必须排在本函数
    **之后** —— 顺序反过来会出现"指针指向已删索引"的窗口,那一刻库是破的;
    先摘指针再删数据,任何时刻崩溃都只留下无主目录(可由 ``prune`` 清掉)。

    清单里没有该游戏(或库还没有清单)时**不新建、不改写**,原样返回 —— 卸载
    不负责制造一份空清单。

    Args:
        library_root: 库根目录。
        game: 游戏 id。

    Returns:
        Manifest: 摘除后的清单对象。

    Raises:
        IncompatibleLibrary: 既有 ``manifest.json`` 的 schema 不兼容。
        OSError: 写入失败。

    复杂度:
        时间 O(清单大小),空间同阶。
    """
    current = read_manifest(library_root)
    if current is None or all(item.id != game for item in current.games):
        if current is None:
            # 没有清单 = 没有指针可摘;返回空清单让调用方按"没装"处理。
            return Manifest(SCHEMA, DEFAULT_TOOL_VERSION, _utc_now(), [])
        return current
    remaining = [item for item in current.games if item.id != game]
    m = Manifest(current.schema, current.tool_version, _utc_now(), remaining)
    write_manifest_atomic(library_root, m)
    return m
