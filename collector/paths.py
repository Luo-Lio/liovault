"""兼容旧导入路径的共享资源路径约定。"""

from core.paths import (
    APP_DIR_NAME,
    WRITABLE_ROOT_ENV,
    _game_segment,
    _is_frozen,
    _writable_root,
    default_cache_dir,
    default_catalog_cache_root,
    default_gap_report_path,
    default_index_path,
    default_library_path,
    default_report_path,
    default_update_index_path,
    default_update_manifest_path,
    default_vendor_root,
    resource_root,
    writable_root,
)

__all__ = [
    "APP_DIR_NAME",
    "WRITABLE_ROOT_ENV",
    "_game_segment",
    "_is_frozen",
    "_writable_root",
    "default_cache_dir",
    "default_catalog_cache_root",
    "default_gap_report_path",
    "default_index_path",
    "default_library_path",
    "default_report_path",
    "default_update_index_path",
    "default_update_manifest_path",
    "default_vendor_root",
    "resource_root",
    "writable_root",
]
