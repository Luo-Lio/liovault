"""采集器的资源路径约定,同时兼容源码运行与 PyInstaller 冻结运行。"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

#: 平台用户数据目录下的应用目录名(可写数据落在这里,不落安装目录)。
APP_DIR_NAME = "dmm-story-vault"

#: 游戏 id 允许的字符。默认数据路径会把它拼进目录名,因此不能含路径分隔符或 ``..``。
_GAME_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: 默认可写数据根的环境变量名。非空时所有 ``default_*`` 路径改由它拼出,
#: 测试借此把默认路径整体重定向到临时目录,不覆盖真实 ``data/``。
WRITABLE_ROOT_ENV = "DSV_DATA_ROOT"

#: 用户选择的存储根环境变量名。
STORAGE_ROOT_ENV = "DSV_STORAGE_ROOT"

#: 便携模式标记文件名。放在冻结 exe 同目录时,用户数据、可写数据与默认库
#: 都改到 exe 所在目录,不读取本机已安装版本的设置。
PORTABLE_MARKER = "portable.txt"

_STORAGE_ROOT: Path | None = None


def set_storage_root(path: str | os.PathLike[str] | None) -> Path | None:
    """设置进程内存储根;传入 ``None`` 或空白字符串时清空。

    Args:
        path: 绝对存储目录,或用于清空的 ``None``/空白字符串。

    Returns:
        Path | None: 已保存的路径;清空时为 ``None``。

    Raises:
        ValueError: 路径展开后不是绝对路径。
    """
    global _STORAGE_ROOT
    if path is None or (isinstance(path, str) and not path.strip()):
        _STORAGE_ROOT = None
        return None
    root = Path(path).expanduser()
    if not root.is_absolute():
        raise ValueError(f"存储根必须是绝对路径: {path}")
    _STORAGE_ROOT = root
    return root


def storage_root() -> Path | None:
    """返回存储根;环境变量优先于进程内设置。

    Raises:
        ValueError: 非空环境变量展开后不是绝对路径。
    """
    override = os.environ.get(STORAGE_ROOT_ENV, "").strip()
    if override:
        root = Path(override).expanduser()
        if not root.is_absolute():
            raise ValueError(f"存储根必须是绝对路径: {override}")
        return root
    return _STORAGE_ROOT


def _is_frozen() -> bool:
    """判断当前进程是否由 PyInstaller 冻结程序运行。

    Returns:
        bool: 进程具有 ``sys._MEIPASS`` 时返回 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    return hasattr(sys, "_MEIPASS")


def portable_root(
    executable: str | Path | None = None, *, frozen: bool | None = None
) -> Path | None:
    """返回冻结程序的便携根目录;没有标记时返回 ``None``。

    标记文件固定为 :data:`PORTABLE_MARKER`,放在 exe 同目录。源码态默认不启用,
    避免开发时误把仓库当成便携包。

    Args:
        executable: 冻结程序路径;``None`` 时取 ``sys.executable``。
        frozen: 覆盖冻结判断;``None`` 时按 ``sys._MEIPASS`` 判断。

    Returns:
        Path | None: 标记存在时返回 exe 所在目录的绝对路径,否则 ``None``。

    复杂度:
        时间 O(路径长度 + 一次文件检查),空间 O(1)。
    """
    is_frozen = _is_frozen() if frozen is None else bool(frozen)
    if not is_frozen:
        return None
    candidate = Path(executable or sys.executable)
    if not str(candidate).strip():
        return None
    root = candidate.expanduser().resolve().parent
    return root if (root / PORTABLE_MARKER).is_file() else None


def apply_portable_environment(
    executable: str | Path | None = None, *, frozen: bool | None = None
) -> Path | None:
    """启用便携模式所需的环境变量。

    ``LOCALAPPDATA`` 改到 ``<exe>/user-data``,``DSV_DATA_ROOT`` 与
    ``DSV_STORAGE_ROOT`` 改到 exe 所在目录。库落在 ``<exe>/library-root``;
    用户数据仍位于 ``<exe>/user-data/dmm-story-vault``。

    Args:
        executable: 冻结程序路径;``None`` 时取 ``sys.executable``。
        frozen: 覆盖冻结判断;``None`` 时按 ``sys._MEIPASS`` 判断。

    Returns:
        Path | None: 启用时返回 exe 所在目录,否则 ``None``。

    复杂度:
        时间/空间 O(1),一次文件检查除外。
    """
    root = portable_root(executable, frozen=frozen)
    if root is None:
        return None
    os.environ["LOCALAPPDATA"] = str(root / "user-data")
    os.environ[WRITABLE_ROOT_ENV] = str(root)
    os.environ[STORAGE_ROOT_ENV] = str(root)
    return root


def resource_root() -> Path:
    """返回只读资源根目录。

    Returns:
        Path: 冻结态为 ``Path(sys._MEIPASS)``，源码态为 ``LioVault/`` 发布目录。

    复杂度:
        时间/空间 O(1)。
    """
    if _is_frozen():
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[1]


def default_vendor_root() -> Path:
    """返回本机第三方运行时目录。

    依次检查打包内置、源码仓库与冻结程序旁边的位置,取第一个存在的目录:

    - 冻结态:``<_MEIPASS>/vendor``(exe 内置),再退到 ``<当前工作目录>/vendor``;
    - 源码态:``<发布根>/vendor``(源码包解压后的同目录),再退到
      ``<发布根>/../vendor``(仓库布局)。

    都不存在时返回该形态的预期位置,供调用方按缺失处理。

    Returns:
        Path: 第三方运行时根目录;不保证存在。
    """
    if _is_frozen():
        bundled = resource_root() / "vendor"
        external = Path.cwd() / "vendor"
        return bundled if bundled.is_dir() else external
    bundled = resource_root() / "vendor"
    if bundled.is_dir():
        return bundled
    return resource_root().parent / "vendor"


def _writable_root() -> Path:
    """返回默认可写数据根目录。

    存储根非空时优先取存储根;否则使用 ``DSV_DATA_ROOT``。两个来源都未设置
    时保持既有冻结态/源码态行为。

    Returns:
        Path: 存储根、环境变量指定的数据根,或冻结态当前工作目录/源码态发布
        目录的同级 Git 工作区根目录。

    复杂度:
        时间/空间 O(1)。
    """
    root = storage_root()
    if root is not None:
        return root
    override = os.environ.get(WRITABLE_ROOT_ENV, "").strip()
    if override:
        return Path(override)
    return Path.cwd() if _is_frozen() else resource_root().parent


def writable_root() -> Path:
    """返回默认可写数据根目录(对外公开的稳定入口)。

    更新下载、安装结果等程序级数据需要和库数据放在同一个可写根下;此前只有
    私有 ``_writable_root``,服务层不应直接依赖私有名。

    Returns:
        Path: 生效的存储根;未设置时为 ``DSV_DATA_ROOT`` 指定目录,再否则冻结
        态为当前工作目录、源码态为发布目录的父目录。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root()


def _game_segment(game: str) -> str:
    """校验游戏 id 可以安全地作为数据子目录名。

    Args:
        game: 游戏 id(如 ``tskx``、``dotabyss``)。

    Returns:
        str: 原样返回的游戏 id。

    Raises:
        ValueError: 为空、含路径分隔符、``..`` 或其它不允许的字符。

    复杂度:
        时间/空间 O(游戏 id 长度)。
    """
    if not isinstance(game, str) or not _GAME_SEGMENT_RE.fullmatch(game) or ".." in game:
        raise ValueError(f"游戏 id 不能用作数据子目录: {game!r}")
    return game


def default_index_path(game: str) -> Path:
    """返回某游戏下载清单的默认路径。

    数据按游戏分目录(``data/index/<game>/``)。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/index/<game>/<game>.download.json``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "index" / _game_segment(game) / f"{game}.download.json"


def default_cache_dir(game: str) -> Path:
    """返回某游戏 bundle 缓存目录的默认路径。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/cache/<game>/bundle``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "cache" / _game_segment(game) / "bundle"


def default_catalog_cache_root(game: str) -> Path:
    """返回某游戏清单缓存根的默认路径。

    ``fetch_snapshot`` 会在本路径下再拼一层 ``catalog/``，因此清单文件最终落在
    ``<data-root>/data/cache/<game>/catalog``。注意它与 :func:`default_cache_dir`
    （bundle 缓存目录）语义不同，不可混用。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/cache/<game>``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "cache" / _game_segment(game)


def default_library_hint() -> Path:
    """返回默认库目录但不创建目录;存储根优先于平台用户数据目录。

    取值:

    - 已设置存储根:``<storage-root>/library-root``;
    - Windows:``%LOCALAPPDATA%/dmm-story-vault/library-root``;
    - 其余平台(以及 Windows 上 ``LOCALAPPDATA`` 缺失时):
      ``~/.local/share/dmm-story-vault/library-root``。

    Returns:
        Path: 库根目录(不保证存在)。

    复杂度:
        时间/空间 O(1)。
    """
    root = storage_root()
    if root is not None:
        return root / "library-root"
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        data_root = Path(os.environ["LOCALAPPDATA"])
    else:
        data_root = Path.home() / ".local" / "share"
    return data_root / APP_DIR_NAME / "library-root"


def default_library_path() -> Path:
    """返回默认库目录并创建它;已设置存储根时位于其 ``library-root`` 下。

    Returns:
        Path: 库根目录(**已创建**)。

    Raises:
        OSError: 目录无法创建(不吞错,避免"以为建好了")。

    复杂度:
        时间/空间 O(1)(一次 mkdir 系统调用)。
    """
    path = default_library_hint()
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_gap_report_path(game: str) -> Path:
    """返回某游戏缺口归因报告的默认路径。

    与覆盖报告同目录、不同文件名:两份报告是同一代际的两种视角,放一起便于对照,
    但 ``coverage.json`` 由采集流水线写、``gap-attribution.json`` 由 ``dsv gaps``
    写,分开命名才不会互相覆盖。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/reports/<game>/gap-attribution.json``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "reports" / _game_segment(game) / "gap-attribution.json"


def default_report_path(game: str) -> Path:
    """返回某游戏覆盖报告的默认路径。

    报告是诊断产物,按游戏分目录,避免两游戏的同名报告互相覆盖。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/reports/<game>/coverage.json``；冻结态不写入
        ``sys._MEIPASS``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "reports" / _game_segment(game) / "coverage.json"


def default_update_manifest_path(game: str) -> Path:
    """返回官方更新清单的默认路径。

    清单是每次更新的盘点报告,与覆盖报告同目录但独立命名,避免互相覆盖。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/reports/<game>/update-manifest.json``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "reports" / _game_segment(game) / "update-manifest.json"


def default_update_index_path(game: str) -> Path:
    """返回一次更新下载用的收窄清单路径。

    收窄清单只含本次真正要下载的条目,由 ``dsv update`` 生成;它不是官方全量
    下载清单,不能拿它判断更新范围。

    Args:
        game: 游戏 id。

    Returns:
        Path: ``<data-root>/data/index/<game>/<game>.update.json``。

    Raises:
        ValueError: 游戏 id 不能作为目录名。

    复杂度:
        时间/空间 O(1)。
    """
    return _writable_root() / "data" / "index" / _game_segment(game) / f"{game}.update.json"
