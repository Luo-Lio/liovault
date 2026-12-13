"""程序版本、发行形态与安装根目录。

程序更新需要三个与运行方式有关的事实,集中在本模块,避免服务层各自猜测:

- :data:`APP_VERSION` —— 当前程序版本,发布新版本时只改这一处;
- :func:`distribution_kind` —— 当前是源码树还是 PyInstaller 单文件;
- :func:`install_root` —— 更新时要整体替换的目录(源码树)或目录(exe 所在目录)。

版本比较按 ``MAJOR.MINOR.PATCH`` 数字段比较,忽略前导 ``v``、预发布后缀与
构建元数据。更新只做「候选版本是否高于当前版本」这一种判断,不实现完整的
SemVer 区间运算。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from core.paths import resource_root

#: 当前程序版本。发布程序包时由发布工具读取并写入更新清单。
APP_VERSION = "0.7.22"

#: 版本号允许的前导 ``v``、三段数字、可选预发布与构建元数据。
_VERSION_RE = re.compile(
    r"^[vV]?(\d+)\.(\d+)\.(\d+)"
    r"(?:-([0-9A-Za-z.-]+))?"
    r"(?:\+[0-9A-Za-z.-]+)?$"
)


def parse_version(text: str) -> tuple[int, int, int, str]:
    """解析版本号。

    Args:
        text: 形如 ``0.2.0``、``v0.2.0`` 或 ``0.2.0-rc.1`` 的版本字符串。

    Returns:
        tuple: ``(major, minor, patch, prerelease)``;没有预发布后缀时最后一项为空串。

    Raises:
        ValueError: 不是可识别的三段版本号。

    复杂度:
        时间/空间 O(版本字符串长度)。
    """
    if not isinstance(text, str):
        raise ValueError(f"版本号必须是字符串: {text!r}")
    match = _VERSION_RE.fullmatch(text.strip())
    if match is None:
        raise ValueError(f"无法识别的版本号: {text!r}")
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        match.group(4) or "",
    )


def normalize_version(text: str) -> str:
    """把版本号归一成不带前导 ``v`` 的原始形态。

    Args:
        text: 版本字符串。

    Returns:
        str: 去掉首尾空白与前导 ``v`` 的版本;格式非法时原样返回去空白结果。

    复杂度:
        时间/空间 O(版本字符串长度)。
    """
    stripped = text.strip() if isinstance(text, str) else ""
    return stripped[1:] if stripped[:1] in ("v", "V") else stripped


def compare_versions(left: str, right: str) -> int:
    """比较两个版本号。

    数字段逐段比较;数字段完全相同时,有预发布后缀的版本低于没有后缀的版本,
    两个都有后缀时按字符串比较。构建元数据不参与比较。

    Args:
        left: 左版本。
        right: 右版本。

    Returns:
        int: ``left < right`` 为 ``-1``,相等为 ``0``,``left > right`` 为 ``1``。

    Raises:
        ValueError: 任一版本号不合法。

    复杂度:
        时间/空间 O(版本字符串长度)。
    """
    left_major, left_minor, left_patch, left_pre = parse_version(left)
    right_major, right_minor, right_patch, right_pre = parse_version(right)
    for left_num, right_num in (
        (left_major, right_major),
        (left_minor, right_minor),
        (left_patch, right_patch),
    ):
        if left_num != right_num:
            return -1 if left_num < right_num else 1
    if left_pre == right_pre:
        return 0
    if not left_pre:
        return 1
    if not right_pre:
        return -1
    return -1 if left_pre < right_pre else 1


def is_newer(candidate: str, current: str) -> bool:
    """判断候选版本是否严格高于当前版本。

    Args:
        candidate: 候选版本。
        current: 当前版本。

    Returns:
        bool: 候选高于当前时为 ``True``;相等或更低为 ``False``。

    Raises:
        ValueError: 任一版本号不合法。

    复杂度:
        时间/空间 O(版本字符串长度)。
    """
    return compare_versions(candidate, current) > 0


def is_frozen() -> bool:
    """判断当前进程是否由 PyInstaller 冻结程序运行。

    Returns:
        bool: 具有 ``sys.frozen`` 或 ``sys._MEIPASS`` 时为 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    return bool(getattr(sys, "frozen", False)) or hasattr(sys, "_MEIPASS")


def distribution_kind() -> str:
    """返回当前发行形态。

    Returns:
        str: ``"frozen"``(单文件 exe)或 ``"source"``(源码树)。

    复杂度:
        时间/空间 O(1)。
    """
    return "frozen" if is_frozen() else "source"


def frozen_layout() -> str:
    """返回冻结程序的文件布局。

    单文件形态每次启动把运行时解压到 Temp 的 ``_MEI`` 目录,文件夹
    (onedir)形态则把 ``_internal`` 放在 exe 同目录的程序文件夹里;
    杀毒软件对前者的拦截概率明显更高,诊断与更新安装路径要靠这个区分。

    Returns:
        str: ``"onedir"``、``"onefile"`` 或 ``"source"``。
    """
    if not is_frozen():
        return "source"
    meipass = Path(getattr(sys, "_MEIPASS", "") or "")
    if meipass.name == "_internal":
        return "onedir"
    if (Path(sys.executable).resolve().parent / "_internal").is_dir():
        return "onedir"
    return "onefile"


def install_root() -> Path:
    """返回程序更新时要整体替换的根路径。

    Returns:
        Path: 冻结态为当前 exe 所在目录;源码态为 ``LioVault/`` 发布目录。

    复杂度:
        时间/空间 O(1)。
    """
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return resource_root()


def executable_path() -> Path | None:
    """返回冻结态的单文件 exe 路径。

    Returns:
        Path | None: 冻结态为当前 exe;源码态为 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    return Path(sys.executable).resolve() if is_frozen() else None


def restart_command() -> list[str]:
    """构造更新后重启当前程序的命令参数。

    冻结态用目标 exe 替换参数首位;源码态沿用当前 Python 解释器与脚本/模块参数。
    只做字符串整理,不检查目标是否存在。

    Returns:
        list[str]: 可直接交给 ``subprocess.Popen`` 的参数列表。

    复杂度:
        时间/空间 O(参数个数)。
    """
    if is_frozen():
        return [str(Path(sys.executable).resolve()), *sys.argv[1:]]
    original = list(getattr(sys, "orig_argv", []) or [])
    if original:
        return original
    return [sys.executable, *sys.argv]
