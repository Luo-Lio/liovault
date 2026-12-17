"""取包:下载 UnityFS bundle(命中缓存也要校验、失败要退避重试)与包完整性检查。

迁移自 ``tools/fetch_assets.py`` 的 ``no_proxy_opener`` / ``declared_size`` /
``check_bundle`` / ``fetch_bundle``,并加强两点:

1. **缓存命中也要校验**:命中本地缓存时同样执行魔数 + 声明长度校验;校验失败则把
   该缓存改名为 ``<name>.bad`` 隔离,再重新取包。
2. **失败语义**:``429`` / ``5xx`` / 网络错误 → 退避重试,``attempts=3`` 上限;
   其余 ``4xx``(非 429)→ 立即失败;重试耗尽抛 ``RuntimeError``,消息里保留
   ``HTTP <码>`` 或「网络失败」以便报告区分。退避等待走**注入的 ``sleep``**
   (测试传 ``lambda s: None``,不真等待)。
3. **预期哈希(落实审查意见 A)**:``expected_sha256`` 非空时,**缓存命中与下载完成后
   都必须比对实际 SHA-256**;不符 → 把该缓存隔离为 ``.bad`` 并重取,重取后仍不符 →
   ``RuntimeError``,且**校验不过的字节不得留在缓存里**。``None`` 时只做结构校验
   (:func:`check_bundle`),把实测 SHA-256 留给上层记入清单(首次采集上游不提供
   bundle 权威哈希 —— 这是**诚实限制**:首次下载无法证明"取对了包",只能保证
   "结构合法且此后字节不变")。

复杂度:``declared_size`` / ``check_bundle`` 只读固定长度的头,与包体积无关;
``fetch_bundle`` 为 I/O 线性(读缓存或下载均为 O(包体积)),最坏尝试 ``attempts`` 次。
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import ntpath
import os
import pathlib
import ssl
import struct
import threading
import time
import urllib.error
import urllib.request

from core.fsutil import atomic_write_text

#: UnityFS 包签名(所有 bundle 都以它开头)。
MAGIC = b"UnityFS\x00"
#: 校验失败的缓存被改名成该后缀,避免下次运行重复踩坑。
BAD_SUFFIX = ".bad"
#: 单次取包的 socket 超时(秒)。
DEFAULT_TIMEOUT = 300
#: 退避基数(秒):第 n 次失败后等 ``BASE * 2**(n-1)``,上限见 :data:`BACKOFF_MAX_SECONDS`。
BACKOFF_BASE_SECONDS = 1.0
#: 单次退避上限(秒),避免服务端长时间不可用时等太久。
BACKOFF_MAX_SECONDS = 30.0


def _extended_path(path) -> str:
    """把 Windows 绝对路径转换为扩展长度路径,其它平台保持原样。"""
    raw = os.fspath(path)
    if os.name != "nt" or not isinstance(raw, str) or not ntpath.isabs(raw):
        return raw
    if raw.startswith("\\\\?\\"):
        return raw
    raw = ntpath.normpath(raw)
    if raw.startswith("\\\\"):
        return "\\\\?\\UNC\\" + raw[2:]
    return "\\\\?\\" + raw


#: Windows 在目录项或空间耗尽时返回的错误码(ERROR_CANNOT_MAKE)。
_ERROR_CANNOT_MAKE = 82
#: 缓存目录无法新建文件时给用户看的说明。
_CACHE_FULL_HINT = (
    "缓存目录已满,无法写入缓存文件(常见于 FAT32 单目录条目上限);"
    "请清理缓存目录或改用 NTFS/exFAT 磁盘"
)


def cache_file(cache_dir, bundle: str) -> pathlib.Path:
    """返回 bundle 在缓存里的落点:按包名摘要分片,避免单目录条目耗尽。

    FAT32 单目录最多 65,534 个 32 字节目录项,长文件名每 13 个字符占一项,
    还要各加一项 8.3 短名。上万个长名包平铺在一个目录里会先撞上这个上限,
    新建文件返回 ``ERROR_CANNOT_MAKE``(Python 显示为 ``PermissionError``)。
    按摘要前两位分成 256 个子目录后,单个目录只剩几十个包。

    Args:
        cache_dir: 缓存根目录。
        bundle: 包名。

    Returns:
        Path: ``<cache_dir>/<两位十六进制>/<bundle>``。

    复杂度:
        时间/空间 O(包名长度)。
    """
    shard = hashlib.sha256(bundle.encode("utf-8")).hexdigest()[:2]
    return pathlib.Path(cache_dir) / shard / bundle


def _migrate_legacy_cache(cache_root: pathlib.Path, bundle: str, path: pathlib.Path) -> None:
    """把旧版平铺缓存搬进分片目录(尽力而为,失败按未命中处理)。

    旧布局把所有包平铺在缓存根下,FAT32 上那个目录早已占满。搬迁是同卷改名,
    不复制字节;失败(被占用、无权限)就放弃,调用方会重新下载。

    Args:
        cache_root: 缓存根目录。
        bundle: 包名。
        path: 分片后的目标路径。

    Returns:
        None

    复杂度:
        时间 O(包名长度 + 一次改名),空间 O(1)。
    """
    legacy = cache_root / bundle
    if pathlib.Path(_extended_path(path)).exists():
        return
    if not pathlib.Path(_extended_path(legacy)).is_file():
        return
    try:
        pathlib.Path(_extended_path(path.parent)).mkdir(parents=True, exist_ok=True)
        os.replace(_extended_path(legacy), _extended_path(path))
    except OSError:
        return
    legacy_meta = legacy.with_name(legacy.name + ".meta")
    if pathlib.Path(_extended_path(legacy_meta)).is_file():
        with contextlib.suppress(OSError):
            os.replace(
                _extended_path(legacy_meta),
                _extended_path(path.with_name(path.name + ".meta")),
            )


def no_proxy_opener() -> urllib.request.OpenerDirector:
    """返回直连(不使用系统代理)的 opener。

    Returns:
        urllib.request.OpenerDirector: 空 ``ProxyHandler`` 的 opener,任何请求都不走代理。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tls13_opener() -> urllib.request.OpenerDirector:
    """返回强制 TLS 1.3 的直连 opener。

    2026-10-30 实测 DOTABYSS 官方 CDN:同一 URL 用 TLS 1.2 握手会被 CloudFront
    以 403 ``Request blocked`` 拒绝,强制 TLS 1.3 后返回 200;这是边缘节点的协议
    策略,不是包不存在或缺少授权。默认 opener 仍按系统协商,只在收到 403 时改用
    这个 opener 重试一次,避免把旧服务器(只支持 TLS 1.2)直接挡死。

    Returns:
        urllib.request.OpenerDirector: 最低 TLS 1.3、同样不走代理的 opener。
    """
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context)
    )


def declared_size(raw: bytes) -> int | None:
    """读 UnityFS 头里声明的文件总长(UnityFS 是大端)。

    头部布局:``MAGIC(8) | version(int32) | unityVersion(cstr) | unityRevision(cstr) | size(int64)``。

    Args:
        raw: 包原始字节。

    Returns:
        int | None: 头部声明的总长;字节太少、魔数不符或字段被截断时返回 ``None``。
    """
    if len(raw) < 16 or raw[:8] != MAGIC:
        return None
    o = 8 + 4                                   # 跳过签名与 version
    for _ in range(2):                          # unityVersion / unityRevision
        end = raw.find(b"\x00", o)
        if end < 0:
            return None
        o = end + 1
    if o + 8 > len(raw):
        return None
    return struct.unpack_from(">q", raw, o)[0]


def check_bundle(raw: bytes) -> tuple[bool, str]:
    """包校验:魔数 + 头部声明长度 == 实际字节数。

    Args:
        raw: 包原始字节。

    Returns:
        tuple[bool, str]: ``(True, "ok")`` 表示通过;否则 ``(False, 说明)``,
        说明里保留魔数实值或「声明长度 x != 实际 y」以便定位截断。
    """
    if raw[:8] != MAGIC:
        return False, f"魔数不是 UnityFS({raw[:8]!r})"
    size = declared_size(raw)
    if size is None:
        return False, "头部读不出声明长度"
    if size != len(raw):
        return False, f"声明长度 {size} != 实际 {len(raw)}(包被截断?)"
    return True, "ok"


def fetch_bundle(cdn: str, bundle: str, cache_dir, opener=None, sleep=time.sleep, attempts=3,
                 expected_sha256=None, catalog_version="", accept_republished=False) -> bytes:
    """取包:优先用本地缓存(命中也要校验),否则从 CDN 下载(失败退避重试)。

    流程:① 缓存存在且非空 → :func:`check_bundle`(结构)+ 预期哈希比对;通过且
    **缓存戳与 ``catalog_version`` 一致** → 直接返回(不联网);``catalog_version``
    非空且与缓存戳不一致(官方更新过清单)→ 对 URL 发 HEAD 比对
    ETag/Content-Length,官方同名重发过内容就用新字节并重新盖戳(官方会把同名
    bundle 重新发布——缓存按名命中会拿到旧内容,实测剧情包的章节数会增加);
    再验证失败则把缓存 ``os.replace`` 成 ``<bundle>.bad``
    隔离;② 拼
    ``cdn + bundle`` 下载,``429`` / ``5xx`` / 网络错误退避重试(最多 ``attempts`` 次),
    其余 ``4xx`` 立即失败;③ 下载结果同样校验(结构 + 预期哈希),不通过则不写缓存并
    抛错(坏包/哈希不符的字节都不留进缓存)。

    Args:
        cdn: CDN 基地址(以 ``/`` 结尾),与 ``bundle`` 拼成下载 URL。
        bundle: 包名(形如 ``<hash>.bundle``),同时是缓存文件名。
        cache_dir: 缓存目录(Path 或 str;下载前自动创建)。
        opener: 可注入的 opener(测试用);``None`` 时用 :func:`no_proxy_opener`。
        sleep: 退避等待函数,签名 ``sleep(seconds)``(测试注入 ``lambda s: None``)。
        attempts: 总尝试次数上限(3)。
        expected_sha256: 已知的包 SHA-256(64 位 hex);``None`` / 空串 → 只做结构校验
            (首次采集没有权威哈希,此时由上层把实测哈希记入清单供后续比对)。
        catalog_version: 本次采集的清单版本(``source_asset_version``)。
            缓存按它盖戳:一致 → 零网络;不一致(官方更新过清单)→ HEAD 验鲜
            一次并重新盖戳。空串 → 纯缓存模式(不验鲜,兼容无清单上下文的
            调用)。HEAD 失败(离线/被拒)回退缓存,不让验鲜拖垮采集。
        accept_republished: 允许把「稳定且结构完整」的同名重发内容当成官方新
            版本。默认 ``False``,哈希不符仍直接失败;只有确认 CDN 会在同名
            bundle 下替换内容的调用方(例如 DOTABYSS 官方取源)才打开。打开时
            同一 URL 必须连续两次取到完全相同的字节才会接受,实测哈希随后由
            采集回写清单。

    Returns:
        bytes: 通过校验的包原始字节。

    Raises:
        ValueError: ``attempts < 1``(无尝试可言)。
        RuntimeError: HTTP 错误(消息含 ``HTTP <码>``)、网络失败(消息含
            ``网络失败``)、重试耗尽、下载结果结构校验不通过,或哈希与
            ``expected_sha256`` 不符。
    """
    if attempts < 1:
        raise ValueError(f"attempts 必须 >= 1,收到 {attempts!r}")

    cache_root = pathlib.Path(cache_dir).absolute()
    path = cache_file(cache_root, bundle)
    _migrate_legacy_cache(cache_root, bundle, path)
    cached = _read_valid_cache(path, expected_sha256)
    republished = False
    if cached is not None:
        if catalog_version and _cache_stale(cdn + bundle, path, opener or no_proxy_opener(), catalog_version):
            # 官方更新过清单且远端内容已变:当作未命中,走下载路径取新内容。
            cached = None
            republished = True
        else:
            return cached

    url = cdn + bundle
    injected = opener is not None
    opener = opener or no_proxy_opener()
    tls13_tried = False
    failure = ""
    first_mismatch: str | None = None
    for attempt in range(1, attempts + 1):
        try:
            with opener.open(urllib.request.Request(url), timeout=DEFAULT_TIMEOUT) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:   # 必须排在 URLError 之前(HTTPError 是其子类)
            if exc.code == 403 and not injected and not tls13_tried:
                # 官方 CDN 对 TLS 1.2 握手统一回 403;换 TLS 1.3 再试一次,
                # 不占用重试预算之外的额外逻辑,也不对注入的 opener 改行为。
                failure = f"HTTP {exc.code}: {url}"
                tls13_tried = True
                opener = tls13_opener()
                continue
            if not _is_retryable_status(exc.code):
                raise RuntimeError(f"HTTP {exc.code}: {url}") from exc
            failure = f"HTTP {exc.code}: {url}"
        except urllib.error.URLError as exc:
            failure = f"网络失败: {url} ({exc.reason})"
        except TimeoutError:
            # socket 读超时不一定被 urllib 包成 URLError；这一项是 2026-10-23
            # 289 组立绘补采在单包挂住时整批退出的直接原因，必须按网络失败重试。
            failure = f"网络超时: {url}"
        except (OSError, http.client.IncompleteRead) as exc:
            # 2026-10-31 实测：CDN 在响应体读到一半时可能直接断连，抛
            # ``RemoteDisconnected`` / ``ConnectionResetError``（都是 OSError）或
            # ``IncompleteRead``（HTTPException，不是 OSError）。这些异常发生在
            # ``read()`` 阶段，不会被 urllib 包成 URLError，不捕获就会像这次一样
            # 中途整批退出。它们都是可重试的传输失败，走同一套退避。
            failure = f"网络中断: {url} ({type(exc).__name__})"
        else:
            ok, why = check_bundle(raw)
            if not ok:
                # 字节不完整的包:同一 URL 再取大概率还是坏包,直接失败(不写缓存)。
                raise RuntimeError(f"bundle {url} 校验失败:{why}")
            if not republished and not _hash_matches(raw, expected_sha256):
                actual = hashlib.sha256(raw).hexdigest()
                if not accept_republished:
                    # 哈希不符同理:重取大概率仍不符,立即失败,且坏字节不进缓存。
                    # (验鲜确认官方重发时跳过:清单里的旧实测哈希描述的是旧内容,
                    # 新字节以结构校验为准,实测值随后由采集回写清单。)
                    raise RuntimeError(f"bundle {url} SHA-256 不符:期望 {expected_sha256},实际 {actual}")
                # 官方会在同名 bundle 下重发内容,而清单里的实测摘要来自旧版本。
                # 单次响应不足以区分「重发」与「损坏」:同 URL 再取一次,两次字节
                # 完全一致且结构校验通过才接受,实测值随后由采集回写清单。
                if first_mismatch is None:
                    first_mismatch = actual
                    failure = f"哈希不符({actual[:12]}),同 URL 再取一次确认是否官方重发"
                    if attempt < attempts:
                        sleep(_backoff_seconds(attempt))
                        continue
                    # 最后一次尝试才拿到不符内容(前面的尝试耗在网络错误上):
                    # 双次核对不能被重试预算挤掉,这里补一次确认请求。
                    try:
                        with opener.open(
                            urllib.request.Request(url), timeout=DEFAULT_TIMEOUT
                        ) as resp:
                            confirmed = resp.read()
                    except (urllib.error.URLError, OSError, TimeoutError,
                            http.client.IncompleteRead) as exc:
                        raise RuntimeError(
                            f"bundle {url} SHA-256 不符:期望 {expected_sha256},实际 {actual}"
                            f"(确认请求失败:{type(exc).__name__})"
                        ) from exc
                    ok, why = check_bundle(confirmed)
                    if not ok:
                        raise RuntimeError(f"bundle {url} 校验失败:{why}")
                    confirmed_hash = hashlib.sha256(confirmed).hexdigest()
                    if confirmed_hash != actual:
                        raise RuntimeError(
                            f"bundle {url} SHA-256 不稳定:两次为 {actual} / {confirmed_hash}"
                        )
                    raw = confirmed
                elif actual != first_mismatch:
                    raise RuntimeError(
                        f"bundle {url} SHA-256 不稳定:两次为 {first_mismatch} / {actual}"
                    )
            _retry_locked(
                lambda: pathlib.Path(_extended_path(path.parent)).mkdir(
                    parents=True, exist_ok=True
                )
            )
            # 默认参数绑定本次的 raw:重试闭包不能捕获循环变量。
            try:
                _retry_locked(
                    lambda data=raw: _write_cache_bytes(path, data)
                )
            except PermissionError as exc:
                if getattr(exc, "winerror", None) == _ERROR_CANNOT_MAKE:
                    raise PermissionError(
                        errno.EACCES, _CACHE_FULL_HINT, os.fspath(path)
                    ) from exc
                raise
            headers = getattr(resp, "headers", None)
            etag = (headers.get("ETag") if headers is not None else "") or ""
            _write_meta(path, etag.strip(), catalog_version)
            return raw
        if attempt < attempts:                  # 最后一次失败不再空等
            sleep(_backoff_seconds(attempt))
    raise RuntimeError(f"取包失败(共尝试 {attempts} 次):{failure}")


def _cache_stale(url: str, cache_path: pathlib.Path, opener, catalog_version: str) -> bool:
    """缓存戳与清单版本不一致时,HEAD 验一次远端是否重发过内容。

    缓存戳是下载时写下的 ``<bundle>.meta`` JSON(``{"etag","version"}``)。
    戳一致 → 直接信任(零网络);不一致 → HEAD 比对 ETag(无 ETag 记录时
    退化为 Content-Length 对文件大小),一致就重新盖戳(内容没变,只是清单
    版本走了),不同则判陈旧。HEAD 失败(离线/被拒)→ 回退缓存,不阻断采集。

    Args:
        url: 包的完整 URL。
        cache_path: 缓存文件路径(旁挂 ``.meta``)。
        opener: 取源对象。
        catalog_version: 本次清单版本。

    Returns:
        bool: 需要重新下载为 ``True``;可继续用缓存为 ``False``。

    复杂度:
        时间 O(至多一次 HEAD),空间 O(1)。
    """
    meta = _read_meta(cache_path)
    if meta.get("version") == catalog_version:
        return False
    try:
        request = urllib.request.Request(url, method="HEAD")
        with opener.open(request, timeout=DEFAULT_TIMEOUT) as resp:
            remote_etag = (resp.headers.get("ETag") or "").strip()
            remote_length = resp.headers.get("Content-Length") or ""
    except (urllib.error.URLError, OSError, ValueError):
        return False
    changed: bool | None = None
    if meta.get("etag") and remote_etag:
        changed = meta["etag"] != remote_etag
    elif remote_length.isdigit():
        try:
            changed = pathlib.Path(_extended_path(cache_path)).stat().st_size != int(remote_length)
        except OSError:
            changed = None
    if changed is None:
        return False  # 无法判定:宁可用缓存,不冒重下失败的风险
    if not changed:
        # 内容未变:盖新版本戳,下个同版本任务恢复零网络路径。
        _write_meta(cache_path, meta.get("etag", ""), catalog_version)
    return changed


def _read_meta(cache_path: pathlib.Path) -> dict:
    """读缓存旁挂 meta(JSON;损坏/缺失为空 dict)。"""
    import json as _json

    meta_path = cache_path.with_name(cache_path.name + ".meta")
    try:
        value = _json.loads(
            pathlib.Path(_extended_path(meta_path)).read_text(encoding="utf-8")
        )
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(cache_path: pathlib.Path, etag: str, version: str) -> None:
    """写缓存旁挂 meta(ETag 基准 + 清单版本戳)。"""
    import json as _json

    meta_path = cache_path.with_name(cache_path.name + ".meta")
    with contextlib.suppress(OSError):
        atomic_write_text(
            _extended_path(meta_path),
            _json.dumps({"etag": etag, "version": version}),
            fsync=False,
        )


def _write_cache_bytes(path: pathlib.Path, data: bytes) -> None:
    """先写同目录临时文件再整文件替换,让并发读方只看到完整的旧/新文件。

    取消后的守护下载线程仍可能收尾写同一个包,新任务同时在读写缓存;临时文件
    + ``os.replace`` 避免读写方看到被截断的半截文件。替换失败(如 FAT32 目录项
    耗尽)而目标文件存在时退回直接覆盖,不因改名失败让同一个包永远失败。

    Args:
        path: 缓存文件路径(未加扩展长度前缀)。
        data: 完整包字节。

    Returns:
        None

    Raises:
        OSError: 临时文件写入与替换都失败。
    """
    target = pathlib.Path(_extended_path(path))
    temporary = target.with_name(
        f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        temporary.write_bytes(data)
        try:
            os.replace(temporary, target)
        except OSError:
            # 改名失败(被占用、目录项耗尽):覆盖已有目标文件,新文件则原样抛出。
            target.write_bytes(data)
    finally:
        with contextlib.suppress(OSError):
            if temporary.exists():
                temporary.unlink()


#: 缓存文件被短暂占用(杀毒、索引器、同步盘)时的重试间隔(秒)。
#: Windows 上这类占用通常几百毫秒内释放;一直占用就按原错误抛出。
_CACHE_RETRY_DELAYS = (0.2, 0.5, 1.0)


def _retry_locked(operation, sleep=time.sleep, delays=_CACHE_RETRY_DELAYS):
    """执行一次缓存 I/O,遇到 ``PermissionError`` 按固定间隔重试。

    Args:
        operation: 无参数可调用对象,返回 I/O 结果。
        sleep: 等待函数(测试注入 ``lambda seconds: None``)。
        delays: 每次失败后的等待秒数;全部用完后仍失败就抛出。

    Returns:
        任意: ``operation`` 的返回值。

    Raises:
        PermissionError: 重试预算用完仍被占用。
    """
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except PermissionError as exc:
            # 目录项或空间耗尽(ERROR_CANNOT_MAKE)不是短暂占用,重试没有意义。
            if getattr(exc, "winerror", None) == _ERROR_CANNOT_MAKE:
                raise
            if attempt >= len(delays):
                raise
            sleep(delays[attempt])
    raise AssertionError("unreachable")


def _read_valid_cache(path: pathlib.Path, expected_sha256: str | None = None) -> bytes | None:
    """读缓存并校验(结构 + 预期哈希);坏缓存改名隔离。

    Args:
        path: 缓存文件路径。
        expected_sha256: 已知的包 SHA-256;``None`` / 空串 → 只做结构校验。

    Returns:
        bytes | None: 命中且校验通过的字节;未命中、结构不合法或哈希不符返回 ``None``
        (后两种情况下缓存会被改名为 ``<name>.bad``,改名失败时保留原文件;
        调用方都应重新取包,写入会覆盖原文件)。
    """
    extended_path = pathlib.Path(_extended_path(path))
    if not extended_path.is_file():
        return None
    if _retry_locked(lambda: extended_path.stat().st_size) == 0:
        return None
    raw = _retry_locked(extended_path.read_bytes)
    ok, _why = check_bundle(raw)
    if ok and _hash_matches(raw, expected_sha256):
        return raw
    # 隔离失败不能中止任务:随后的下载会覆盖这个文件。实测 FAT32 目录项
    # 耗尽时改名永久失败,若在这里抛出,同一个包会让每个任务都失败。
    with contextlib.suppress(OSError):
        _retry_locked(lambda: os.replace(
            _extended_path(path), _extended_path(path.with_name(path.name + BAD_SUFFIX))
        ))
    return None


def _hash_matches(raw: bytes, expected_sha256: str | None) -> bool:
    """实际 SHA-256 是否与预期一致(无预期时视为通过)。

    Args:
        raw: 包原始字节。
        expected_sha256: 预期 SHA-256(64 位 hex,大小写不敏感);``None`` / 空串 →
            首次采集没有权威哈希,只做结构校验,返回 ``True``。

    Returns:
        bool: 有预期且不符时为 ``False``。
    """
    if not expected_sha256:
        return True
    return hashlib.sha256(raw).hexdigest() == expected_sha256.lower()


def _is_retryable_status(code: int) -> bool:
    """该 HTTP 状态码是否值得重试。

    Args:
        code: HTTP 状态码。

    Returns:
        bool: ``429``(限流)与 ``5xx``(服务端临时故障)为 ``True``;
        其余状态码(含其它 ``4xx``)是永久失败,不重试。
    """
    return code == 429 or 500 <= code < 600


def _backoff_seconds(attempt: int) -> float:
    """第 ``attempt`` 次失败后的退避时长(指数退避,带上限)。

    Args:
        attempt: 已失败的尝试序号(从 1 起)。

    Returns:
        float: ``BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)``,不超过
        :data:`BACKOFF_MAX_SECONDS`;attempt=1/2/3 → 1.0/2.0/4.0 秒。
    """
    return min(BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)), BACKOFF_MAX_SECONDS)
