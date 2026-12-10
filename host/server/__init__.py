"""本地观看服务包。"""

from host.routes import VIEWER_CSP
from host.server import _common as _common_module
from host.server import host as _host_module
from host.server._common import (  # noqa: F401 - 保持旧 host.server 导入面
    _COMPRESSIBLE_TYPES,
    _POSIX_LOCAL_PATH,
    _WINDOWS_LOCAL_PATH,
    API_MAX_BODY,
    GZIP_CACHE_MAX_ENTRIES,
    GZIP_CACHE_MIN_BYTES,
    GZIP_MIN_BYTES,
    LIBRARY_URL_PREFIX,
    LOGIN_ASSETS,
    LOOPBACK_HOSTS,
    MAX_CONNECTIONS,
    NO_CACHE_HEADERS,
    NO_STORE_HEADERS,
    OPEN_API_PATHS,
    RANGE_IGNORE,
    RANGE_SLICE,
    RANGE_UNSATISFIABLE,
    READ_METHODS,
    REMOTE_API_PATHS,
    SECRET_HEADERS,
    SOCKET_TIMEOUT,
    _ApiError,
    _compress_if_accepted,
    _config_doc,
    _connection_local_ip,
    _gzip_cache,
    _gzip_cache_lock,
    _gzip_cached,
    _gzip_lookup,
    _gzip_wanted,
    _json_bytes,
    _local_interface_hosts,
    _not_modified,
    _parse_range,
    _safe_plugin_install_error,
    merge_settings_doc,
)
from host.server.handler import _RequestHandler
from host.server.host import LibraryHost, _LimitedThreadingHTTPServer, build_handler

__all__ = [
    "VIEWER_CSP",
    "LibraryHost",
    "_LimitedThreadingHTTPServer",
    "_RequestHandler",
    "build_handler",
]


def __getattr__(name: str):
    """把内部名字的读取转发到拆出的模块,保持旧 ``host.server`` 导入面。"""
    for module in (_common_module, _host_module):
        try:
            return getattr(module, name)
        except AttributeError:
            continue
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
