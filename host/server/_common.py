"""观看服务的共享常量与无状态工具。"""

from __future__ import annotations

import gzip
import hashlib
import ipaddress
import re
import threading
from collections.abc import Mapping
from datetime import timezone
from email.utils import parsedate_to_datetime

from core.jsonutil import default_json_bytes
from core.library.library_json import read_library
from core.library.schema import SCHEMA
from host.netinfo import local_ipv4_addresses
from host.settings import Settings, SettingsError

_WINDOWS_LOCAL_PATH = re.compile(r"(?i)(?<![\w])(?:[a-z]:[\\/]|\\\\)[^\s,;)]*")
_POSIX_LOCAL_PATH = re.compile(r"(?<![\w:])/(?:[^/\s,;]+/)*[^/\s,;)]*")


def _safe_plugin_install_error(error: Exception) -> str:
    """避免插件安装异常把本机临时目录或安装目录写入 API 响应。"""
    message = str(error)
    message = _WINDOWS_LOCAL_PATH.sub("[本机路径]", message)
    return _POSIX_LOCAL_PATH.sub("[本机路径]", message)


def merge_settings_doc(current: Settings, patch: dict) -> Settings:
    """把**部分更新**的请求体合并进当前设置(白名单键,其余键忽略)。

    Args:
        current: 当前设置。
        patch: 请求体(只带要改的键;``schema`` 键忽略)。

    Returns:
        Settings: 合并后的新设置。

    Raises:
        ValueError: 任一键取值非法(沿用 :class:`Settings` 的校验文案)。

    复杂度:
        时间/空间 O(1)。
    """
    if "libraryRoot" in patch:
        # 库位置不是普通设置:直接改字符串不会迁移/校验目录,也不会切换运行中的
        # 服务。只允许走 /api/library/migrate 或 /api/library/adopt。
        raise ValueError("库位置请通过存储接口修改")
    if "storageRoot" in patch:
        # 存储根决定资源、清单、缓存、插件与更新的落点;只改字符串不会复制
        # 现有数据,也不会重启相关服务。它由首次启动向导或显式 --storage 写入。
        raise ValueError("存储位置请通过首次启动向导或 --storage 修改")
    doc = current.to_dict()
    doc.pop("schema", None)
    for key in (
        "port", "lanEnabled", "lanAddress", "downloadWorkers", "taskRetentionDays",
        "proxyMode", "proxyUrl",
    ):
        if key in patch:
            doc[key] = patch[key]
    try:
        return Settings.from_dict({**doc, "schema": 1})
    except SettingsError as exc:
        raise ValueError(str(exc)) from exc

#: 方法白名单:其余方法在已登记路径上一律 405。
READ_METHODS = frozenset({"GET", "HEAD"})

#: 登录页依赖的静态文件:必须未认证可读,否则登录页自己加载不出来。
LOGIN_ASSETS = frozenset({"/app/pages/login/style.css", "/app/pages/login/page.js"})

#: 未认证也允许的 ``/api`` 路径:登录、配对兑换与状态查询本身不能要求先登录。
OPEN_API_PATHS = frozenset({
    "/api/session",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/pairing/redeem",
})

# 非本机只开放观看接口与建立/结束会话所需的认证接口。
REMOTE_API_PATHS = frozenset({
    ("/api/session", "GET"),
    ("/api/session", "HEAD"),
    ("/api/auth/status", "GET"),
    ("/api/auth/status", "HEAD"),
    ("/api/apps", "GET"),
    ("/api/apps", "HEAD"),
    ("/api/games", "GET"),
    ("/api/games", "HEAD"),
    ("/api/auth/login", "POST"),
    ("/api/auth/logout", "POST"),
    ("/api/auth/pairing/redeem", "POST"),
    # 汉化是观看侧的内容偏好:译文经本机服务从白名单来源取回,
    # 已认证的局域网设备(手机浏览器、APK)也应能使用。
    ("/api/translations/fetch", "GET"),
    ("/api/translations/fetch", "HEAD"),
})

#: 允许的 ``Host`` 主机名(端口不参与判定):只服务本机回环,防 DNS rebinding。
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: 库的 URL 前缀(也是 ``/config.json`` 里 ``libraryRoot`` 的取值)。
LIBRARY_URL_PREFIX = "/lib"

#: 响应头:库内数据与合成文档不缓存;观看层静态文件每次校验。
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}
#: ``/config.json`` 携带令牌 → 除 no-store 外再加 Pragma(**不设 CORS 头**)。
SECRET_HEADERS = {"Cache-Control": "no-store, no-cache", "Pragma": "no-cache"}
#: JSON 与文本压缩的最小字节数:更小的载荷压不出收益,不值得花 CPU。
GZIP_MIN_BYTES = 1024

#: 可压缩的响应类型:库内 JSON/纯文本与观看层 HTML/CSS/JS。图片、视频不压。
_COMPRESSIBLE_TYPES = frozenset({
    "application/json",
    "text/html",
    "text/javascript",
    "text/css",
    "text/plain",
    "image/svg+xml",
})

#: 大件的 gzip 结果缓存:星骑士的 index.json 有 100 MB,每次请求重压约 1 s。
#: 1 MB 以上的文档与观看层脚本才缓存,并按「路径 + mtime_ns + 大小」作键,
#: 文件一改立刻失效,不会把旧内容当成新内容发出去。
GZIP_CACHE_MIN_BYTES = 1 * 1024 * 1024
#: 缓存条目上限:各游戏的索引、剧情文档与几个大脚本;再多说明库结构变了,淘汰最早的。
GZIP_CACHE_MAX_ENTRIES = 8
_gzip_cache: dict[tuple[str, int, int], bytes] = {}
_gzip_cache_lock = threading.Lock()

#: 单连接的套接字超时(秒):读写停摆的连接不该永远占着线程。
SOCKET_TIMEOUT = 60.0

#: 同时服务的连接数上限:ThreadingHTTPServer 每连接一线程,给个盖子;
#: 观看层是家庭局域网场景,64 个并发连接绰绰有余。
MAX_CONNECTIONS = 64

#: 任务 API 的请求体上限(与退役的向导服务一致):payload 是范围参数,64 KiB 绰绰有余。
API_MAX_BODY = 64 * 1024


class _ApiError(Exception):
    """任务 API 的显式失败(status + 简短原因 + 可选响应头)。"""

    def __init__(self, status: int, message: str, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = dict(headers) if headers else {}


#: 本机网卡地址快照(首次需要时收集一次;网卡热插拔需要重启服务,可接受)。
_LOCAL_HOSTS_CACHE: frozenset[str] | None = None


def _local_interface_hosts() -> frozenset[str]:
    """收集本机全部网卡的地址字符串(Host 白名单的 LAN 扩展)。

    与面板地址共用 :func:`host.netinfo.local_ipv4_addresses`：过滤链路本地
    与回环地址，避免把 DNS 返回的过期或外部地址当成网卡地址。

    Returns:
        frozenset[str]: 网卡地址(小写);收集失败为空集(fail-closed)。

    复杂度:
        时间 O(网卡数)(首调用;之后 O(1)),空间 O(网卡数)。
    """
    global _LOCAL_HOSTS_CACHE
    if _LOCAL_HOSTS_CACHE is None:
        hosts = {address.lower() for address in local_ipv4_addresses("0.0.0.0")}
        _LOCAL_HOSTS_CACHE = frozenset(hosts)
    return _LOCAL_HOSTS_CACHE


def _connection_local_ip(connection) -> str | None:
    """取当前连接实际使用的本机 IPv4 地址。

    客户端从哪块网卡进来，二维码就该优先用哪块：远程经 VPN 打开面板时，
    这个地址就是 VPN 地址，不需要猜哪块网卡是「外网」或「内网」。

    Args:
        connection: 已接受的套接字或等价对象（测试可注入 ``getsockname``）。

    Returns:
        str | None: 非回环、非未指定的 IPv4 地址；取不到时为 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    try:
        address = connection.getsockname()[0]
    except (AttributeError, IndexError, OSError, TypeError):
        return None
    try:
        parsed = ipaddress.IPv4Address(str(address))
    except ValueError:
        return None
    if parsed.is_loopback or parsed.is_unspecified:
        return None
    return str(parsed)


def _config_doc(library_root) -> dict:
    """构造 ``/config.json`` 文档。

    ``libraryId`` 来自库标记 ``library.json``:服务自身只读,补写
    发生在 ``serve`` 启动前;标记损坏会让本响应显式 500,而不是静默省略。
    向导端点字段已退役:任务 API 就在**本服务**的同源 ``/api`` 上。

    Args:
        library_root: 库根目录(读 ``library.json`` 用)。

    Returns:
        dict: ``{"schema","libraryRoot","libraryId"}``(标记缺失时无 ``libraryId``)。

    复杂度:
        时间/空间 O(1)。
    """
    mark = read_library(library_root)
    doc = {"schema": SCHEMA, "libraryRoot": LIBRARY_URL_PREFIX}
    if mark is not None:
        doc["libraryId"] = mark.library_id
    return doc


def _json_bytes(doc: Mapping) -> bytes:
    """把文档序列化为响应体(UTF-8,不转义非 ASCII,末尾补换行)。

    Args:
        doc: 可 JSON 序列化的映射。

    Returns:
        bytes: 响应体字节。

    复杂度:
        时间 O(文档大小),空间同阶。
    """
    return default_json_bytes(doc)


#: :func:`_parse_range` 的三种结论:切片、范围不可满足、无法识别(忽略,整档返回)。
RANGE_SLICE = "slice"
RANGE_UNSATISFIABLE = "unsat"
RANGE_IGNORE = "ignore"


def _parse_range(header: str | None, size: int) -> tuple[str, int, int]:
    """解析单个 ``bytes=`` 范围(RFC 7233 的常用子集)。

    只支持**单段**范围:``start-end``、``start-``、``-suffix``。多段、非 ``bytes``
    单位、语法畸形(含 ``last < first``)一律按规范忽略 → 返回整档;范围起点越过
    文件末尾 → 不可满足(416)。

    Args:
        header: 请求的 ``Range`` 头(原样,可 ``None``)。
        size: 表示实体的大小(字节)。

    Returns:
        tuple[str, int, int]: ``(RANGE_IGNORE, 0, 0)`` 忽略整档返回;
            ``(RANGE_UNSATISFIABLE, 0, 0)`` 转 416;``(RANGE_SLICE, start, stop)``
            为闭开区间 ``[start, stop)``。

    复杂度:
        时间/空间 O(1)。
    """
    if not header:
        return (RANGE_IGNORE, 0, 0)
    spec = header.strip()
    if not spec.lower().startswith("bytes="):
        return (RANGE_IGNORE, 0, 0)
    spec = spec[6:].strip()
    if "," in spec or size == 0:
        # 多段范围不支持;空实体没有任何可满足的范围。
        return ((RANGE_IGNORE, 0, 0) if ("," in spec) else (RANGE_UNSATISFIABLE, 0, 0))
    match = re.fullmatch(r"(\d*)-(\d*)", spec)
    if match is None:
        return (RANGE_IGNORE, 0, 0)
    first, last = match.group(1), match.group(2)
    if first == "" and last == "":
        return (RANGE_IGNORE, 0, 0)
    if first == "":
        # 后缀形式 ``bytes=-N``:最后 N 字节(超出文件长度则取整档)。
        suffix = int(last)
        if suffix == 0:
            return (RANGE_UNSATISFIABLE, 0, 0)
        length = min(suffix, size)
        return (RANGE_SLICE, size - length, size)
    start = int(first)
    if start >= size:
        return (RANGE_UNSATISFIABLE, 0, 0)
    stop = min(int(last) + 1, size) if last else size
    if stop <= start:
        # ``bytes=5-2`` 这类 last < first:语法畸形,忽略。
        return (RANGE_IGNORE, 0, 0)
    return (RANGE_SLICE, start, stop)


def _compress_if_accepted(
    body: bytes,
    content_type: str,
    accept_encoding: str | None,
    cache_key: tuple[str, int, int] | None = None,
) -> tuple[bytes, dict[str, str]]:
    """按客户端接受度对 JSON 正文做 gzip(小载荷与不接受的客户端原样返回)。

    Args:
        body: 响应正文。
        content_type: 响应的 ``Content-Type``。
        accept_encoding: 请求的 ``Accept-Encoding`` 头(可 ``None``)。
        cache_key: 大件的缓存键(路径、``mtime_ns``、大小);``None`` 表示不缓存。

    Returns:
        tuple[bytes, dict[str, str]]: ``(正文, 附加响应头)``;压缩时附加头含
            ``Content-Encoding`` 与 ``Vary``,否则为空。

    复杂度:
        时间 O(正文大小)(压缩,命中缓存时 O(1)),空间同阶。
    """
    if not _gzip_wanted(content_type, accept_encoding) or len(body) < GZIP_MIN_BYTES:
        return (body, {})
    headers = {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
    if cache_key is not None and len(body) >= GZIP_CACHE_MIN_BYTES:
        return (_gzip_cached(cache_key, body), headers)
    # mtime=0:同内容产出同字节,测试可断言;HTTP 语义不受影响。
    return (gzip.compress(body, compresslevel=6), headers)


def _gzip_cached(key: tuple[str, int, int], body: bytes) -> bytes:
    """取大件 JSON 的 gzip 结果,没有就压一次并记住。

    压缩在锁外做:同一份文件被两个连接同时请求时,两边都压一遍也只会存一份,
    比把整个服务串行化在大文件的 CPU 上更划算。

    Args:
        key: ``(路径, mtime_ns, 大小)``;文件一改键就变,旧结果自然不再命中。
        body: 待压缩的 JSON 正文。

    Returns:
        bytes: gzip 后的正文。

    复杂度:
        时间 O(正文大小)(仅首次),空间 O(压缩后大小);条目数超过上限时淘汰最早的一条。
    """
    with _gzip_cache_lock:
        hit = _gzip_cache.get(key)
    if hit is not None:
        return hit
    packed = gzip.compress(body, compresslevel=6)
    with _gzip_cache_lock:
        if len(_gzip_cache) >= GZIP_CACHE_MAX_ENTRIES:
            _gzip_cache.pop(next(iter(_gzip_cache)))
        _gzip_cache[key] = packed
    return packed


def _gzip_lookup(key: tuple[str, int, int]) -> bytes | None:
    """查大件 JSON 的 gzip 缓存:命中时连原文件都不必读。

    Args:
        key: ``(路径, mtime_ns, 大小)``。

    Returns:
        bytes | None: 命中的压缩正文;未命中返回 ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    with _gzip_cache_lock:
        return _gzip_cache.get(key)


def _gzip_wanted(content_type: str, accept_encoding: str | None) -> bool:
    """客户端是否接受这份正文的 gzip。

    Args:
        content_type: 响应的 ``Content-Type``。
        accept_encoding: 请求的 ``Accept-Encoding`` 头(可 ``None``)。

    Returns:
        bool: 头里含 gzip 且正文是可压缩的文本/JSON 时为 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    if "gzip" not in (accept_encoding or "").lower():
        return False
    return content_type.split(";")[0].strip().lower() in _COMPRESSIBLE_TYPES


def _not_modified(header: str | None, mtime: float) -> bool:
    """判断 ``If-Modified-Since`` 是否覆盖文件修改时间。

    Args:
        header: 请求头原值(可 ``None``)。
        mtime: 文件修改时间(``stat().st_mtime``,秒)。

    Returns:
        bool: 请求头是合法 HTTP 日期且不早于 ``mtime``(按整秒)时为 ``True``。

    复杂度:
        时间/空间 O(1)。
    """
    if not header:
        return False
    try:
        parsed = parsedate_to_datetime(header)
    except (TypeError, ValueError, OverflowError):
        return False
    if parsed is None:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(mtime) <= int(parsed.timestamp())


def _content_etag(body: bytes) -> str:
    """按正文内容生成强 ETag。

    观看层 HTML/JS/CSS 用内容而不是 mtime 做验证器：升级解压可能保留旧
    修改时间，按时间比对会把新文件误判成未变化，浏览器于是继续用旧界面。

    Args:
        body: 完整响应正文。

    Returns:
        str: 带双引号的强 ETag。

    复杂度:
        时间 O(正文大小)，空间 O(1)。
    """
    return '"' + hashlib.sha256(body).hexdigest() + '"'


def _etag_matches(header: str | None, etag: str) -> bool:
    """判断 ``If-None-Match`` 是否命中当前 ETag。

    支持 ``*``、逗号分隔列表与 ``W/`` 弱前缀；比较的是不透明标签本身。

    Args:
        header: 请求头原值（可 ``None``）。
        etag: 当前资源的强 ETag（含双引号）。

    Returns:
        bool: 任一候选标签与 ``etag`` 相同，或候选为 ``*``。

    复杂度:
        时间 O(头长度)，空间 O(1)。
    """
    if not header:
        return False
    for candidate in header.split(","):
        value = candidate.strip()
        if value == "*":
            return True
        if value.startswith("W/"):
            value = value[2:]
        if value == etag:
            return True
    return False
