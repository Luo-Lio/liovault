"""跨游戏更新检查契约与共享工具。

游戏模块通过 ``games/index.json`` 的可选 ``update`` 入口提供更新 provider；
provider 只依赖本模块、标准库与自己的游戏代码，不导入 ``host``。host 负责
把请求上下文、路径与网络 opener 准备好，再调用 provider 的 ``check``。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

#: 下载清单头部扫描的字节数。清单可能有上百 MB，版本字段通常在开头。
MANIFEST_HEADER_BYTES = 8192

#: 下载清单版本缓存：路径 → (mtime_ns, size, version)。
_MANIFEST_VERSION_CACHE: dict[str, tuple[int, int, str]] = {}
#: 下载清单规则版本缓存：路径 → (mtime_ns, size, rules_version)。
_MANIFEST_RULES_CACHE: dict[str, tuple[int, int, int | None]] = {}


@dataclass(frozen=True)
class UpdateMode:
    """一个可提交的更新范围。

    Attributes:
        id: 任务 payload 里的 ``update_mode``。
        label: 界面按钮文字。
        description: 按钮下方的说明。
    """

    id: str
    label: str
    description: str


@dataclass(frozen=True)
class UpdateContext:
    """一次更新检查的输入。

    Attributes:
        game: 游戏 id。
        name: manifest 里的显示名。
        pointer: 已安装指针；未安装时不会调用 provider。
        checked_at: 本次检查的 UTC 时间戳。
        refresh: ``True`` 时绕过本机缓存直拉官方。
        library_root: 资源库根目录。
        index_path: 该游戏的下载清单路径。
        catalog_cache_root: 该游戏的 catalog 缓存根。
        cdn: 调用方覆盖的 CDN；``None`` 用 provider 默认值。
        opener: 可注入的网络 opener；``None`` 由 provider 选默认实现。
        network_timeout: 单次网络请求超时秒数。
    """

    game: str
    name: str
    pointer: Mapping[str, Any]
    checked_at: str
    refresh: bool
    library_root: Path
    index_path: Path
    catalog_cache_root: Path
    cdn: str | None = None
    opener: Any | None = None
    network_timeout: float = 8.0


class UpdateProvider(Protocol):
    """游戏模块可选的更新能力。"""

    #: 界面可选的更新范围；第一个作为省略 mode 时的默认值。
    modes: tuple[UpdateMode, ...]
    #: 是否使用通用下载清单（可单独刷新清单）。
    uses_manifest: bool
    #: 当前代码期望的下载清单规则版本；不使用清单时为 ``None``。
    manifest_rules_version: int | None
    #: ``light`` 范围附加到任务 payload 的字段。
    light_payload: Mapping[str, Any]

    def default_manifest_cdn(self) -> str:
        """返回刷新下载清单时的默认 CDN；没有特例时返回空串。"""
        ...

    def check(self, ctx: UpdateContext) -> dict[str, Any]:
        """返回一条字段完整的更新状态项。"""
        ...


class TimeoutOpener:
    """给不接收超时参数的取源调用补上网络超时。"""

    def __init__(self, opener: Any, timeout: float) -> None:
        """保存底层 opener 与单次请求超时秒数。"""
        self.opener = opener
        self.timeout = max(1.0, float(timeout))

    def open(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """转交请求；调用方没显式给超时的时候补上默认值。"""
        if not args and "timeout" not in kwargs:
            kwargs["timeout"] = self.timeout
        return self.opener.open(request, *args, **kwargs)


def timeout_opener(opener: Any, timeout: float) -> TimeoutOpener:
    """用统一超时包装一个 opener。"""
    return TimeoutOpener(opener, timeout)


class CancelRequested(RuntimeError):
    """清单读取过程中收到了取消请求。

    这里不直接抛采集层的 ``Cancelled``：``core`` 不能反向依赖 ``collector``。
    调用方（任务 runner）捕获后转换成任务取消状态。
    """


#: 可取消响应的单次读取块大小。块间检查取消，避免 ``read()`` 一次等到整份响应结束。
CANCEL_READ_CHUNK = 256 * 1024


class _CancelableResponse:
    """把响应体读取拆成小块，并在块间检查取消谓词。"""

    def __init__(self, response: Any, should_cancel: Any) -> None:
        """保存底层响应与取消谓词。"""
        self._response = response
        self._should_cancel = should_cancel

    def _check(self) -> None:
        """收到取消请求时中断当前读取。"""
        if self._should_cancel():
            raise CancelRequested("清单读取已取消")

    def read(self, amt: int | None = None) -> bytes:
        """按块读取；``amt`` 为空时读到 EOF，但仍逐块检查取消。"""
        if amt == 0:
            return b""
        chunks: list[bytes] = []
        remaining = None if amt is None else max(0, int(amt))
        while remaining is None or remaining > 0:
            self._check()
            size = CANCEL_READ_CHUNK if remaining is None else min(CANCEL_READ_CHUNK, remaining)
            chunk = self._response.read(size)
            if not chunk:
                break
            chunks.append(chunk)
            if remaining is not None:
                remaining -= len(chunk)
        return b"".join(chunks)

    def read1(self, amt: int | None = None) -> bytes:
        """兼容 ``read1``：单次读取也不超过一个块，块前检查取消。"""
        self._check()
        size = CANCEL_READ_CHUNK if amt is None else min(CANCEL_READ_CHUNK, max(0, int(amt)))
        if size == 0:
            return b""
        return self._response.read1(size)

    def __getattr__(self, name: str) -> Any:
        """其余响应属性原样转交。"""
        return getattr(self._response, name)

    def __enter__(self) -> _CancelableResponse:
        """进入上下文时让底层响应也进入上下文。"""
        enter = getattr(self._response, "__enter__", None)
        if callable(enter):
            enter()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        """退出上下文时交给底层响应清理。"""
        exit_method = getattr(self._response, "__exit__", None)
        if callable(exit_method):
            return exit_method(exc_type, exc, tb)
        close = getattr(self._response, "close", None)
        if callable(close):
            close()
        return False


class CancelableOpener:
    """给 opener 的响应体补上协作式取消检查。"""

    def __init__(self, opener: Any, should_cancel: Any) -> None:
        """保存底层 opener 与取消谓词。"""
        self.opener = opener
        self.should_cancel = should_cancel

    def open(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        """转交请求；拿到响应后包一层可取消读取。"""
        response = self.opener.open(request, *args, **kwargs)
        return _CancelableResponse(response, self.should_cancel)


def cancelable_opener(opener: Any, should_cancel: Any) -> CancelableOpener:
    """用取消检查包装一个 opener；``should_cancel`` 为空时原样返回。"""
    if should_cancel is None:
        return opener
    return CancelableOpener(opener, should_cancel)


def base_item(
    game: str,
    name: str,
    installed: bool,
    state: str,
    checked_at: str,
    *,
    current_version: str = "",
    latest_version: str = "",
    title: str,
    notes: str = "",
    destructive: bool = False,
    applyable: bool = False,
    size_bytes: int | None = None,
    size_source: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """构造字段完整、顺序固定的游戏更新状态项。"""
    return {
        "id": game,
        "name": name,
        "installed": installed,
        "state": state,
        "currentVersion": current_version,
        "latestVersion": latest_version,
        "title": title,
        "notes": notes,
        "destructive": destructive,
        "applyable": applyable,
        "sizeBytes": size_bytes,
        "sizeSource": size_source,
        "rollbackAvailable": False,
        "reason": reason,
        "checkedAt": checked_at,
    }


def short_version(value: Any) -> str:
    """将版本身份压缩为界面显示的前 16 个字符。"""
    return value[:16] if isinstance(value, str) else ""


def readable_error(exc: Exception) -> str:
    """保证底层异常可读，且空异常仍能给用户提供上下文。"""
    message = str(exc).strip()
    return message or type(exc).__name__


def read_manifest_version(path: Path) -> str:
    """读取下载清单声明的资源版本；缺失或不可读时返回空串。

    清单可能很大，先按文件头扫描版本字段；字段不在头部时才退回完整解析。
    结果按 ``(mtime_ns, size)`` 缓存，主页轮询不会反复读整份 JSON。
    """
    try:
        stat = path.stat()
    except OSError:
        return ""
    key = str(path)
    cached = _MANIFEST_VERSION_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    version = ""
    try:
        with path.open("rb") as handle:
            head = handle.read(MANIFEST_HEADER_BYTES)
        matched = re.search(rb'"source_asset_version"\s*:\s*"([^"]*)"', head)
        if matched is not None:
            version = matched.group(1).decode("utf-8", "replace")
        else:
            document = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(document, Mapping):
                value = document.get("source_asset_version")
                version = value if isinstance(value, str) else ""
    except (OSError, ValueError):
        return ""
    if len(_MANIFEST_VERSION_CACHE) >= 64:
        _MANIFEST_VERSION_CACHE.clear()
    _MANIFEST_VERSION_CACHE[key] = (stat.st_mtime_ns, stat.st_size, version)
    return version


def read_manifest_rules_version(path: Path) -> int | None:
    """读取下载清单声明的投影规则版本；缺失或不可读时返回 ``None``。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _MANIFEST_RULES_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    rules: int | None = None
    try:
        with path.open("rb") as handle:
            head = handle.read(MANIFEST_HEADER_BYTES)
        matched = re.search(rb'"rules_version"\s*:\s*([0-9]+)', head)
        if matched is not None:
            rules = int(matched.group(1))
    except (OSError, ValueError):
        return None
    if len(_MANIFEST_RULES_CACHE) >= 64:
        _MANIFEST_RULES_CACHE.clear()
    _MANIFEST_RULES_CACHE[key] = (stat.st_mtime_ns, stat.st_size, rules)
    return rules


def estimate_update_bytes(
    download_index: Mapping[str, Any], current_index_path: Path
) -> int | None:
    """估算一次游戏更新还需要下载的字节数。

    官方下载清单的 bundle 引用带 ``bytes`` 时，与当前索引里的
    ``source_bundles`` 做差集；同名且摘要一致视为本地已有，不重复计入。
    清单没有尺寸、当前索引不可读或存在未知尺寸的新包时返回 ``None``，
    界面显示「更新大小未知」，不拿旧数据凑数字。
    """
    entries = download_index.get("entries")
    if not isinstance(entries, list):
        return None
    try:
        current_doc = json.loads(current_index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    current_entries = current_doc.get("entries") if isinstance(current_doc, Mapping) else None
    if not isinstance(current_entries, list):
        return None

    current_names: set[str] = set()
    current_digests: dict[str, set[str]] = {}
    for entry in current_entries:
        if not isinstance(entry, Mapping):
            continue
        for ref in entry.get("source_bundles") or ():
            if not isinstance(ref, Mapping):
                continue
            name = ref.get("name")
            if not isinstance(name, str) or not name:
                continue
            current_names.add(name)
            digest = ref.get("sha256")
            if isinstance(digest, str) and digest:
                current_digests.setdefault(name, set()).add(digest)

    seen: set[str] = set()
    total = 0
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        for ref in entry.get("bundle_refs") or ():
            if not isinstance(ref, Mapping):
                continue
            name = ref.get("name")
            if not isinstance(name, str) or not name or name in seen:
                continue
            seen.add(name)
            digest = ref.get("sha256")
            digest = digest if isinstance(digest, str) else ""
            if name in current_names:
                local_digests = current_digests.get(name, set())
                if not digest or not local_digests or digest in local_digests:
                    # 没有摘要可比的旧索引按同名视为已有，避免把全量重采误报成增量。
                    continue
            size = ref.get("bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                return None
            total += size
    return total
