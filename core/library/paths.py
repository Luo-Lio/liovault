"""库路径与寻址规则。

提供「库内相对路径」的安全校验与资源相对路径的组装:

- :func:`normalize_relative` —— 规范化并校验相对路径(拒绝穿越/绝对路径/盘符/UNC/
  保留设备名/ADS/禁用字符/控制字符等);
- :func:`size_table_key` —— 把相对路径折成文件大小表的键(Windows 大小写不敏感);
- :func:`is_reserved_name` —— 判断单个名字是否为 Windows 保留设备名;
- :func:`sha8` —— 校验并截取 SHA-256 十六进制摘要的前 8 位(分桶用);
- :func:`asset_relpath` —— 组装 ``assets/<kind>/<sha8>/<原名>`` 形式的资源相对路径。
- :func:`viewer_ext_relpath` —— 校验扩展文件名并组装 ``viewer-ext/<name>``。

`LibraryFile.path` 一律相对「代际根」,因此本模块产出的字符串均为 POSIX 风格
(``/`` 分隔)、不以 ``/`` 开头、且不含 ``.``/``..`` 段。
"""

import os
import re

from core.library.schema import KINDS

# 统一枚举子集唯一定义在 `core.library.schema`,此处复用以免两处漂移。

# Windows 保留设备名(不区分大小写;带扩展名的形式同样保留,如 ``NUL.txt``)。
# 仅 CON/PRN/AUX/NUL/COM1-9/LPT1-9;``COM10``、``con1``、``console`` 不是保留名。
_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# 路径段内禁止出现的字符:Windows 禁用字符 + 冒号(ADS 数据流语法)。
_FORBIDDEN_CHARS = frozenset('<>"|?*:')

# 合法摘要:恰好 64 位小写十六进制。
_HEX64 = re.compile(r"[0-9a-f]{64}")

# 盘符前缀(如 ``C:``);注意先做 ``\`` → ``/`` 归一化再匹配。
_DRIVE_PREFIX = re.compile(r"[A-Za-z]:")


class UnsafePath(ValueError):
    """路径或路径字段不合法(穿越、绝对路径、保留名、禁用字符等)。"""


def is_reserved_name(name: str) -> bool:
    """判断 ``name`` 是否为 Windows 保留设备名。

    判定口径:取**首个点号之前**的部分(即去掉扩展名)后按**大小写不敏感**比对
    ``CON/PRN/AUX/NUL/COM1-9/LPT1-9``。因此 ``CON``、``con``、``CON.txt``、
    ``nul.log``、``com1``、``lpt9`` 均为保留名;``con1``、``COM10``、``console`` 不是。

    Args:
        name: 单个文件名或路径段(不含分隔符)。

    Returns:
        bool: 是保留设备名返回 ``True``,否则 ``False``。

    复杂度:
        时间/空间 O(1)(名字长度不计)。
    """
    stem = name.split(".", 1)[0].lower()
    return stem in _RESERVED_STEMS


def _check_segment(segment: str) -> None:
    """校验单个路径段;不合法则抛 :class:`UnsafePath`。

    拒绝:空段、``.``、``..``、保留设备名、以点或空格结尾、控制字符
    (U+0000–U+001F 与 U+007F)、Windows 禁用字符 ``<>"|?*`` 与 ``:``。

    Args:
        segment: 待校验的路径段(已按 ``/`` 切分)。

    Raises:
        UnsafePath: 段不合法。

    复杂度:
        时间 O(len(segment)),空间 O(1)。
    """
    if segment in ("", ".", ".."):
        raise UnsafePath(f"非法路径段: {segment!r}")
    if is_reserved_name(segment):
        raise UnsafePath(f"保留设备名: {segment!r}")
    # 尾点/尾空格在 Windows 上会被静默剥离,导致「落盘名 ≠ 记录名」,必须拒绝。
    if segment[-1] in (".", " "):
        raise UnsafePath(f"路径段以点或空格结尾: {segment!r}")
    for ch in segment:
        code = ord(ch)
        if code <= 0x1F or code == 0x7F:
            raise UnsafePath(f"路径段含控制字符: {segment!r}")
        if ch in _FORBIDDEN_CHARS:
            raise UnsafePath(f"路径段含禁用字符 {ch!r}: {segment!r}")


def normalize_relative(rel: str) -> str:
    """规范化并校验库内相对路径,返回 POSIX 风格(``/`` 分隔)路径。

    处理顺序:拒绝空串 → ``\\`` 归一化为 ``/`` → 拒绝绝对路径与 UNC(以 ``/`` 开头)
    → 拒绝盘符(``^[A-Za-z]:``)→ 逐段校验(见 :func:`_check_segment`)。

    Args:
        rel: 待规范化的相对路径(可为 Windows 反斜杠形式)。

    Returns:
        str: 规范化后的相对路径,如 ``"a/b/c.png"``。

    Raises:
        UnsafePath: 非字符串、空串、绝对路径、UNC、盘符,或任一路径段不合法。

    复杂度:
        时间 O(len(rel)),空间 O(len(rel))。
    """
    if not isinstance(rel, str) or not rel:
        raise UnsafePath(f"路径须为非空字符串: {rel!r}")
    posix = rel.replace("\\", "/")
    # 归一化后仍以 "/" 开头者:绝对路径("/etc/...")或 UNC("//host/share/...")。
    if posix.startswith("/"):
        raise UnsafePath(f"禁止绝对路径或 UNC 路径: {rel!r}")
    if _DRIVE_PREFIX.match(posix):
        raise UnsafePath(f"禁止盘符路径: {rel!r}")
    segments = posix.split("/")
    for segment in segments:
        _check_segment(segment)
    return "/".join(segments)


def size_table_key(relative: str) -> str:
    """把游戏根相对路径折成文件大小表的键。

    Windows 路径大小写不敏感,``assets/bg/ABCD/A.png`` 与 ``.../a.png`` 指向同一
    文件,扫描表必须用同一口径作键;其它平台原样返回。

    Args:
        relative: ``/`` 分隔的相对路径(通常是 :func:`normalize_relative` 的输出)。

    Returns:
        str: 用于大小表键的相对路径。

    复杂度:
        时间 O(len(relative)),空间 O(len(relative))。
    """
    return relative.casefold() if os.name == "nt" else relative


def sha8(digest_hex: str) -> str:
    """校验 SHA-256 十六进制摘要并返回其前 8 位(分桶目录名)。

    Args:
        digest_hex: 期望为 64 位小写十六进制字符串。

    Returns:
        str: ``digest_hex`` 的前 8 个字符。

    Raises:
        UnsafePath: 长度不为 64、含非 ``[0-9a-f]`` 字符(含大写)或非字符串。

    复杂度:
        时间/空间 O(1)(长度固定 64)。
    """
    if not isinstance(digest_hex, str) or not _HEX64.fullmatch(digest_hex):
        raise UnsafePath(f"非法 SHA-256 摘要(需 64 位小写十六进制): {digest_hex!r}")
    return digest_hex[:8]


def _validate_filename(name: str) -> str:
    """校验 ``original_name`` 为**单个**合法文件名(不含路径分隔符)。

    Args:
        name: 待校验的原文件名。

    Returns:
        str: 原样返回的合法文件名。

    Raises:
        UnsafePath: 非字符串、空串、含 ``/`` 或 ``\\``(非单个文件名),或段校验不通过。

    复杂度:
        时间 O(len(name)),空间 O(1)。
    """
    if not isinstance(name, str) or not name:
        raise UnsafePath(f"original_name 须为非空字符串: {name!r}")
    # 反斜杠先归一化,再确认不含任何分隔符 —— original_name 必须是单个文件名。
    if "/" in name.replace("\\", "/"):
        raise UnsafePath(f"original_name 必须是单个文件名: {name!r}")
    _check_segment(name)
    return name


def asset_relpath(kind: str, digest_hex: str, original_name: str) -> str:
    """组装资源相对路径 ``assets/<kind>/<sha8>/<原名>``(相对代际根)。

    落盘名恒为原文件名;``sha8`` 仅用于分桶。

    Args:
        kind: 资源类别,必须属于 :data:`KINDS`。
        digest_hex: 资源内容的 SHA-256 十六进制摘要(64 位小写)。
        original_name: 原文件名(单个文件名,不含路径分隔符)。

    Returns:
        str: 形如 ``"assets/bg/aaaaaaaa/bg_adv_001_1.png"`` 的相对路径。

    Raises:
        UnsafePath: ``kind`` 不在 :data:`KINDS`、``digest_hex`` 非法,
            或 ``original_name`` 不是合法的单个文件名。

    复杂度:
        时间 O(len(digest_hex) + len(original_name)),空间同阶。
    """
    if kind not in KINDS:
        raise UnsafePath(f"非法 kind: {kind!r}")
    bucket = sha8(digest_hex)
    name = _validate_filename(original_name)
    return f"assets/{kind}/{bucket}/{name}"


def viewer_ext_relpath(name: str) -> str:
    """校验单个观看扩展文件名并返回其代际内相对路径。

    Args:
        name: 不含目录分隔符的文件名，校验与资源原文件名一致。

    Returns:
        str: ``viewer-ext/<name>``，不改名、不猜测扩展名。

    Raises:
        UnsafePath: 名字不是非空字符串，含路径分隔符或非法路径段。

    复杂度:
        时间空间 O(len(name))。
    """
    return f"viewer-ext/{_validate_filename(name)}"


def native_ui_relpath(name: str, asset: str | None = None) -> str:
    """校验原生 UI 规格名(及可选图集文件名)并返回代际内相对路径。

    Args:
        name: 规格名(只允许单个文件名形式的字符串,如 ``tskx``)。
        asset: 可选的图集文件名;省略时返回主文档路径。

    Returns:
        str: ``native-ui/<name>.json``,或 ``native-ui/<name>/<asset>``。

    Raises:
        UnsafePath: 名字非法(含分隔符、穿越段、保留设备名等)。

    复杂度:
        时间空间 O(len(name) + len(asset))。
    """
    stem = _validate_filename(name)
    if asset is None:
        return f"native-ui/{stem}.json"
    return f"native-ui/{stem}/{_validate_filename(asset)}"
