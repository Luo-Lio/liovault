"""只读观看服务的路径解析与静态文件路由。"""

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from core.library.layout import active_game_root, derived_file_path
from core.library.manifest import GENERATIONS_DIR, MANIFEST_NAME
from host.mime import library_mime, viewer_mime

#: 观看层页面/静态文件的 CSP(《CSP 表》第 1 行)。
VIEWER_CSP = (
    "default-src 'self'; img-src 'self' data:; media-src 'self'; script-src 'self'; "
    "style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)

#: 数据响应(``/lib/**``、``/config.json``、``/registry.json``)的 CSP(《CSP 表》第 2 行)。
#: 取值与观看层相同(数据不执行),但单独成常量,按路径下发。
DATA_CSP = VIEWER_CSP

#: 登录页路径:未认证的局域网客户端也允许打开。
LOGIN_PATHS = frozenset({"/login", "/login.html"})
LOGIN_PAGE_PATH = "/app/pages/login/index.html"

#: 旧式物理路径与稳定别名的公共前缀。
DERIVED_DIR = "derived"

#: 魔数嗅探读取的头部字节数(≥ 12 即可覆盖 RIFF…WAVE)。
HEAD_BYTES = 32

#: 旧代际与游戏树版本化索引长缓存:URL 带版本号,同一路径内容永不改写。
IMMUTABLE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}

#: 游戏树可通过稳定 URL 公开的根目录段。
GAME_TREE_SEGMENTS = frozenset(
    {"assets", "story", "view", "viewer-ext", "native-ui", "derived", "index", "overrides"}
)

#: 版本化索引 URL 的文件名格式。
VERSIONED_INDEX_NAME = re.compile(r"g\d+\.json\Z")

#: 内容寻址资产的目录段:``assets/<kind>/<sha256 前 8 位>/…``。
CONTENT_ADDRESS_DIR = re.compile(r"[0-9a-f]{8}\Z")


@dataclass(frozen=True)
class _Route:
    """一条已登记的只读路由。

    Attributes:
        kind: ``"viewer"``(观看层静态文件)或 ``"data"``(库数据/合成文档),决定 CSP。
        file: 要发送的静态文件;合成文档为 ``None``。
        doc: 合成文档名(``"config"`` / ``"registry"``);静态文件为 ``None``。
        mime: 该响应的 ``Content-Type``。
        cache: 覆盖默认缓存头的映射(如 ``generations/**`` 的长缓存);``None`` 时按
            ``kind`` 取默认(库数据 no-store、观看层 no-cache)。
    """

    kind: str
    file: Path | None
    doc: str | None
    mime: str
    cache: Mapping[str, str] | None = None


def _csp_for(kind: str) -> str:
    """按路径类别取 CSP(《CSP 表》按路径下发的唯一入口)。

    Args:
        kind: ``"viewer"`` 或 ``"data"``。

    Returns:
        str: 该路径类别的 CSP。

    复杂度:
        时间/空间 O(1)。
    """
    if kind == "data":
        return DATA_CSP
    return VIEWER_CSP


def _within(root: str, candidate: str) -> bool:
    """判断 ``candidate`` 是否等于 ``root`` 或位于其下(按平台归一大小写)。

    Args:
        root: 白名单根的 realpath。
        candidate: 目标路径的 realpath。

    Returns:
        bool: 在根内为 ``True``。

    复杂度:
        时间/空间 O(路径长度)。
    """
    root_norm = os.path.normcase(root)
    candidate_norm = os.path.normcase(candidate)
    return candidate_norm == root_norm or candidate_norm.startswith(root_norm + os.sep)


def _safe_within(root: Path, rel: str) -> Path | None:
    """把相对路径解析成 ``root`` 内的绝对路径;任何越界形态 → ``None``。

    规则(全部 fail-closed):

    1. ``rel`` 必须非空、不以 ``/`` 开头、不含反斜杠(Windows 分隔符可能绕过段检查);
    2. 任何一段以 ``.`` 开头即拒绝(覆盖 ``.staging``、``.hidden``、``.``、``..``);
    3. ``realpath`` 解析后必须仍落在 ``root`` 内(覆盖符号链接与残余的 ``..``)。

    第 2 条是**先解码再判定**的结果:``%2e%2e`` 在这里与 ``..`` 同样被拒。

    Args:
        root: 白名单根目录。
        rel: 相对路径(POSIX 分隔符)。

    Returns:
        Path | None: 根内的绝对路径(未确认存在);越界为 ``None``。

    复杂度:
        时间 O(路径段数 + 一次 realpath),空间 O(路径长度)。
    """
    if not rel or rel.startswith("/") or "\\" in rel:
        return None
    segments = rel.split("/")
    if any(not segment or segment.startswith(".") for segment in segments):
        return None
    real_root = os.path.realpath(str(root))
    real_candidate = os.path.realpath(os.path.join(real_root, *segments))
    if not _within(real_root, real_candidate):
        return None
    return Path(real_candidate)


def _read_head(path: Path) -> bytes:
    """读取文件开头若干字节(魔数嗅探用);读失败 → 空字节串。

    Args:
        path: 目标文件。

    Returns:
        bytes: 前 :data:`HEAD_BYTES` 个字节;失败时为 ``b""``(按未知类型处理)。

    复杂度:
        时间 O(HEAD_BYTES),空间 O(HEAD_BYTES)。
    """
    try:
        with open(path, "rb") as handle:
            return handle.read(HEAD_BYTES)
    except OSError:
        return b""


def _static_route(root: Path, rel: str, kind: str) -> _Route | None:
    """把观看层相对路径解析成一条静态文件路由(越界/目录 → ``None``)。

    Args:
        root: 观看层静态文件根(``viewer/``)。
        rel: 相对路径。
        kind: 路由类别(``"viewer"``)。

    Returns:
        _Route | None: 命中时为路由。

    复杂度:
        时间 O(路径段数 + realpath + stat),空间 O(1)。
    """
    candidate = _safe_within(root, rel)
    if candidate is None or not candidate.is_file():
        return None
    return _Route(kind, candidate, None, viewer_mime(candidate.name, b""))


def _library_route(root: Path, rel: str) -> _Route | None:
    """按**库根白名单**解析一条库内文件路由。

    入口包括 manifest、旧式物理路径 ``generations/**``、稳定派生路径
    ``derived/<game>/**`` 和当前游戏树的公开段。稳定路径都按清单解析到当前游戏树。
    库根本身不是白名单,``.staging/**`` 与任何点开头的路径都被拒;
    目录请求不返回列表(``is_file()`` 为假 → ``None`` → 404)。

    Args:
        root: 库根目录。
        rel: 去掉 ``/lib/`` 前缀后的相对路径。

    Returns:
        _Route | None: 命中时为路由。

    复杂度:
        时间 O(路径段数 + realpath + stat + 头部读取),空间 O(1)。
    """
    if rel.startswith(DERIVED_DIR + "/"):
        segments = rel.split("/")
        if len(segments) < 3:
            return None
        try:
            resolved = derived_file_path(root, segments[1], "/".join(segments[2:]))
            candidate = _safe_within(root, resolved.relative_to(root).as_posix())
        except (FileNotFoundError, OSError, ValueError):
            return None
        cache = None
    elif rel == MANIFEST_NAME or rel.startswith(GENERATIONS_DIR + "/"):
        candidate = _safe_within(root, rel)
        cache = IMMUTABLE_HEADERS if rel.startswith(GENERATIONS_DIR + "/") else None
    else:
        segments = rel.split("/")
        if len(segments) < 2 or any(not item or item.startswith(".") for item in segments):
            return None
        if segments[1] not in GAME_TREE_SEGMENTS:
            return None
        if segments[1] == "index" and (
            len(segments) != 3 or VERSIONED_INDEX_NAME.fullmatch(segments[2]) is None
        ):
            return None
        try:
            active_root = active_game_root(root, segments[0])
            actual = active_root.joinpath(*segments[1:])
            candidate = _safe_within(root, actual.relative_to(root).as_posix())
        except (OSError, ValueError):
            return None
        cache = (
            IMMUTABLE_HEADERS
            if segments[1] == "index" and VERSIONED_INDEX_NAME.fullmatch(segments[2])
            else None
        )
        # 资产按内容寻址(assets/<kind>/<sha8>/<文件名>):URL 与字节一一对应,
        # 换成新版本只会换 URL,不会改旧 URL 的内容。这类文件给长缓存,播放页
        # 与 Aoharu 预加载才能复用已取回的片段;其余段仍按库数据不缓存。
        if (
            cache is None
            and segments[1] == "assets"
            and len(segments) >= 5
            and CONTENT_ADDRESS_DIR.fullmatch(segments[3])
        ):
            cache = IMMUTABLE_HEADERS
    if candidate is None or not candidate.is_file():
        return None
    return _Route("data", candidate, None, library_mime(candidate.name, _read_head(candidate)), cache)


def game_page_redirects(game_ids: Iterable[str]) -> dict[str, str]:
    """为每个已允许游戏生成三个旧式页面入口到归档页面的映射。"""
    return {
        source: f"/app/games/{game_id}/index.html"
        for game_id in sorted(game_ids)
        for source in (f"/{game_id}", f"/{game_id}/", f"/{game_id}.html")
    }


def game_page_target(path: str, game_ids: Iterable[str]) -> str | None:
    """返回游戏页面旧入口对应的归档页面路径;未登记入口返回 ``None``。"""
    return game_page_redirects(game_ids).get(path)


def is_page_path(path: str, game_ids: Iterable[str]) -> bool:
    """判断路径是否是页面入口,供未认证请求跳转到登录页。

    包括主页、面板、登录页,以及当前允许游戏的入口和目标。
    """
    static_pages = {
        "/", "/panel", "/panel/", *LOGIN_PATHS,
    }
    redirects = game_page_redirects(game_ids)
    return path in static_pages or path in redirects or path in redirects.values()
