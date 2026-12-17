"""翻译源取回与本地缓存。

观看层需要把游戏原文映射成社区译文，但浏览器不能跨域直取翻译站点，因此由
本机服务代为取回。服务只允许访问白名单里的 HTTPS 主机，响应按 URL 摘要缓存，
带条件请求（``If-None-Match`` / ``If-Modified-Since``），离线或上游失败时沿用
上一次成功的内容。

当前接入 ``translation.lolida.best`` 的星騎士翻譯組繁中项目和
``cdn.jsdelivr.net`` 上的 DOTABYSS 汉化文件；来源按主机与路径前缀成对限制，
不要放开任意 URL。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.fsutil import atomic_write_json
from core.version import APP_VERSION

#: 允许取回的翻译源主机与路径前缀；避免把服务当通用代理。
ALLOWED_SOURCE_PREFIXES = frozenset(
    {
        ("translation.lolida.best", "/download/"),
        (
            "cdn.jsdelivr.net",
            "/gh/liuyuns2/Dot-abyess-Lienchu-version@main/"
            "dotabyss-translation-client-version-s88037zz/",
        ),
    }
)

#: 单份译文的响应上限。当前最大组件远小于此值。
MAX_TRANSLATION_BYTES = 16 * 1024 * 1024

#: 缓存后台校验间隔；过期不会阻塞缓存读取。
CACHE_TTL_SECONDS = 24 * 3600.0

#: 单次请求超时（秒）。
DEFAULT_TIMEOUT = 30.0

#: 请求头里的客户端标识。
USER_AGENT = f"LioVault/{APP_VERSION}"

#: 支持的译文变体：原样繁中，或转成简体。
VARIANTS = frozenset({"hant", "hans"})

_OPENCC = None
_OPENCC_LOCK = threading.Lock()


class TranslationSourceError(RuntimeError):
    """翻译源请求失败、响应非法或缓存不可用。"""


def _opencc_convert(text: str) -> str:
    """把台湾繁体译文转成简体；转换器只初始化一次。

    Args:
        text: 繁体中文文本。

    Returns:
        str: 简体文本。

    Raises:
        TranslationSourceError: 未安装 ``opencc-python-reimplemented``。
    """
    global _OPENCC
    try:
        from opencc import OpenCC
    except ImportError:
        raise TranslationSourceError(
            "未安装简体转换依赖 opencc-python-reimplemented"
        ) from None
    with _OPENCC_LOCK:
        if _OPENCC is None:
            _OPENCC = OpenCC("tw2s")
        converter = _OPENCC
    return converter.convert(text)


def validate_variant(variant: str) -> str:
    """校验译文变体。

    Args:
        variant: ``hant``（原样）或 ``hans``（简体）。

    Returns:
        str: 归一后的变体。

    Raises:
        ValueError: 不认识的变体。
    """
    if not isinstance(variant, str) or variant not in VARIANTS:
        raise ValueError("variant 只能是 hant 或 hans")
    return variant


def validate_source_url(url: str) -> str:
    """校验翻译源地址：HTTPS、白名单主机、无凭据、限定路径前缀。

    Args:
        url: 待校验的完整地址。

    Returns:
        str: 去空白后的地址。

    Raises:
        ValueError: 地址为空、协议不是 HTTPS、主机不在白名单、带凭据或路径越界。

    复杂度:
        时间/空间 O(地址长度)。
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("翻译源地址必须是非空字符串")
    text = url.strip()
    parsed = urlsplit(text)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("翻译源地址必须是 HTTPS 地址")
    allowed_prefixes = tuple(
        prefix
        for host, prefix in ALLOWED_SOURCE_PREFIXES
        if parsed.hostname == host
    )
    if not allowed_prefixes:
        raise ValueError(f"翻译源主机不在允许列表: {parsed.hostname}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("翻译源地址不能带用户名或密码")
    if parsed.port not in (None, 443):
        raise ValueError("翻译源地址只能使用默认 HTTPS 端口")
    if not any(parsed.path.startswith(prefix) for prefix in allowed_prefixes):
        raise ValueError("翻译源路径不在允许范围")
    if "#" in text:
        raise ValueError("翻译源地址不能带片段")
    return text


def _is_translation_document(document: Any) -> bool:
    """只接受字符串叶子构成的嵌套 JSON 对象。"""
    if not isinstance(document, dict):
        return False
    return all(
        isinstance(key, str)
        and (
            isinstance(value, str)
            or (isinstance(value, dict) and _is_translation_document(value))
        )
        for key, value in document.items()
    )


def _convert_translation_values(
    document: dict[str, Any], simplify: Callable[[str], str]
) -> dict[str, Any]:
    """递归转换译文叶子，保留原文键与对象结构。"""
    return {
        key: (
            simplify(value)
            if isinstance(value, str)
            else _convert_translation_values(value, simplify)
        )
        for key, value in document.items()
    }


class TranslationSourceService:
    """按 URL 缓存翻译源响应，并在过期后后台做条件请求。"""

    def __init__(
        self,
        *,
        data_root: str | Path,
        opener: Any | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        ttl: float = CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
        simplify: Callable[[str], str] | None = None,
    ) -> None:
        """装配翻译源服务。

        Args:
            data_root: 存储根；缓存落在 ``<存储根>/data/translations``。
            opener: 可注入的 urllib opener；``None`` 时用无代理直连。
            timeout: 单次请求超时秒数。
            ttl: 缓存有效期秒数。
            clock: 可注入的时钟（测试用）。
            simplify: 可注入的繁转简函数；``None`` 时用 OpenCC 的 ``tw2s``。

        Returns:
            None
        """
        self.cache_dir = Path(data_root) / "data" / "translations"
        if opener is None:
            from collector.fetch import no_proxy_opener

            opener = no_proxy_opener()
        self._opener = opener
        self._timeout = max(1.0, float(timeout))
        self._ttl = max(0.0, float(ttl))
        self._clock = clock
        self._simplify = simplify or _opencc_convert
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._conversion_locks_guard = threading.Lock()
        self._conversion_locks: dict[tuple[str, str], threading.Lock] = {}
        self._converted_cache_guard = threading.Lock()
        self._converted_cache: dict[
            tuple[str, str], tuple[Any, Any, int, dict[str, Any]]
        ] = {}
        self._source_generations: dict[str, int] = {}
        self._refreshes_guard = threading.Lock()
        self._refreshing: set[str] = set()

    # --- 对外入口 -------------------------------------------------------------

    def fetch(
        self, url: str, *, refresh: bool = False, variant: str = "hant"
    ) -> dict[str, Any]:
        """取回一份译文；缓存命中时立即返回，过期缓存后台校验。

        Args:
            url: 翻译源地址，必须通过 :func:`validate_source_url`。
            refresh: 同步强制更新，仍会带条件请求头。
            variant: ``hant`` 原样返回，``hans`` 把译文值转成简体。

        Returns:
            dict[str, Any]: 叶子为译文字符串的嵌套原文到译文映射。

        Raises:
            ValueError: 地址或变体不合法。
            TranslationSourceError: 无缓存时网络失败、强制更新失败、响应非 JSON
                对象、超过大小上限，或缺少简体转换依赖。

        复杂度:
            时间 O(响应大小)，空间 O(响应大小)。
        """
        target = validate_source_url(url)
        chosen = validate_variant(variant)
        key = hashlib.sha256(target.encode("utf-8")).hexdigest()
        refresh_in_background = False
        with self._lock_for(key):
            cached, meta = self._read_cache(key)
            if refresh or cached is None:
                document = self._download(target, key, cached, meta)
                _, meta = self._read_cache(key)
            else:
                document = cached
                refresh_in_background = not self._cache_is_fresh(meta)
            with self._converted_cache_guard:
                source_generation = self._source_generations.get(key, 0)
        if refresh_in_background:
            self._start_background_refresh(target, key)
        if chosen == "hans":
            # 只转换译文值；键是游戏原文，必须保持原样才能匹配。
            return self._converted_document(key, document, meta, source_generation)
        return document

    # --- 缓存 -----------------------------------------------------------------

    def _data_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.json"

    def _meta_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.meta.json"

    def _read_cache(self, key: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """读缓存；文件缺失、损坏或形状不对时当作没有缓存。"""
        try:
            document = json.loads(self._data_path(key).read_text(encoding="utf-8"))
            meta = json.loads(self._meta_path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, {}
        if not isinstance(meta, dict):
            return None, {}
        if not _is_translation_document(document):
            return None, {}
        return document, meta

    def _conversion_lock_for(self, key: tuple[str, str]) -> threading.Lock:
        with self._conversion_locks_guard:
            lock = self._conversion_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._conversion_locks[key] = lock
            return lock

    def _converted_document(
        self,
        key: str,
        document: dict[str, Any],
        meta: dict[str, Any],
        source_generation: int,
    ) -> dict[str, Any]:
        """按源缓存元数据复用简体结果，不把转换结果写入磁盘。"""
        cache_key = (key, "hans")
        fetched_at = meta.get("fetchedAt")
        etag = meta.get("etag")
        with self._conversion_lock_for(cache_key):
            with self._converted_cache_guard:
                current_generation = self._source_generations.get(key, 0)
                cached = self._converted_cache.get(cache_key)
                if (
                    current_generation == source_generation
                    and cached is not None
                    and cached[:3] == (fetched_at, etag, source_generation)
                ):
                    return cached[3]

            converted = _convert_translation_values(document, self._simplify)
            with self._converted_cache_guard:
                if self._source_generations.get(key, 0) == source_generation:
                    self._converted_cache[cache_key] = (
                        fetched_at,
                        etag,
                        source_generation,
                        converted,
                    )
            return converted

    def _invalidate_converted_cache(self, key: str) -> None:
        """令此 URL 的转换结果失效；源缓存可能已更新。"""
        with self._converted_cache_guard:
            self._source_generations[key] = self._source_generations.get(key, 0) + 1
            for cache_key in tuple(self._converted_cache):
                if cache_key[0] == key:
                    del self._converted_cache[cache_key]

    def _write_cache(
        self,
        key: str,
        url: str,
        document: dict[str, Any],
        *,
        etag: str | None,
        last_modified: str | None,
    ) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._data_path(key), document)
        atomic_write_json(
            self._meta_path(key),
            {
                "url": url,
                "fetchedAt": self._clock(),
                "etag": etag,
                "lastModified": last_modified,
            },
        )
        self._invalidate_converted_cache(key)

    # --- 下载 -----------------------------------------------------------------

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def _cache_is_fresh(self, meta: dict[str, Any]) -> bool:
        """判断缓存时间戳是否仍在有效期内。"""
        fetched_at = meta.get("fetchedAt")
        return (
            isinstance(fetched_at, (int, float))
            and self._clock() - fetched_at < self._ttl
        )

    def _start_background_refresh(self, url: str, key: str) -> None:
        """为过期缓存启动单个 daemon 刷新线程。"""
        with self._refreshes_guard:
            if key in self._refreshing:
                return
            self._refreshing.add(key)

        thread = threading.Thread(
            target=self._refresh_in_background,
            args=(url, key),
            daemon=True,
        )
        thread.start()

    def _refresh_in_background(self, url: str, key: str) -> None:
        """锁内重新读取缓存并尝试刷新；上游错误不影响已返回内容。"""
        try:
            with self._lock_for(key):
                cached, meta = self._read_cache(key)
                if cached is None or self._cache_is_fresh(meta):
                    return
                with suppress(TranslationSourceError):
                    self._download(url, key, cached, meta)
        finally:
            with self._refreshes_guard:
                self._refreshing.discard(key)

    def _download(
        self,
        url: str,
        key: str,
        cached: dict[str, Any] | None,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        etag = meta.get("etag")
        last_modified = meta.get("lastModified")
        if cached is not None and isinstance(etag, str) and etag:
            headers["If-None-Match"] = etag
        if cached is not None and isinstance(last_modified, str) and last_modified:
            headers["If-Modified-Since"] = last_modified
        request = urllib.request.Request(url, headers=headers)

        try:
            try:
                response = self._opener.open(request, timeout=self._timeout)
            except TypeError:
                # 测试替身可能只接受 Request 一个参数。
                response = self._opener.open(request)
            with response:
                final_url = response.geturl() if hasattr(response, "geturl") else url
                try:
                    validate_source_url(final_url)
                except ValueError as exc:
                    raise TranslationSourceError(f"翻译源重定向到不允许的地址：{exc}") from None
                raw = response.read(MAX_TRANSLATION_BYTES + 1)
                response_headers = getattr(response, "headers", None)
                new_etag = response_headers.get("ETag") if response_headers is not None else None
                new_last_modified = (
                    response_headers.get("Last-Modified") if response_headers is not None else None
                )
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached is not None:
                # 内容未变：只刷新时间戳，保留译文与校验信息。
                self._write_cache(
                    key,
                    url,
                    cached,
                    etag=etag if isinstance(etag, str) else None,
                    last_modified=last_modified if isinstance(last_modified, str) else None,
                )
                return cached
            raise TranslationSourceError(f"翻译源返回 HTTP {exc.code}") from exc
        except TranslationSourceError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None) or str(exc)
            raise TranslationSourceError(f"翻译源读取失败：{reason}") from exc

        if len(raw) > MAX_TRANSLATION_BYTES:
            raise TranslationSourceError("翻译源响应超过大小上限")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise TranslationSourceError("翻译源响应不是有效的 UTF-8 JSON") from None
        if not _is_translation_document(document):
            raise TranslationSourceError(
                "翻译源响应必须是原文到译文的字符串映射，允许嵌套对象但不允许数组或非字符串叶子"
            )

        self._write_cache(
            key,
            url,
            document,
            etag=new_etag if isinstance(new_etag, str) else None,
            last_modified=new_last_modified if isinstance(new_last_modified, str) else None,
        )
        return document
