"""兼容门面：转出采集流水线下载、导出与复用函数。"""

# ruff: noqa: RUF100

from __future__ import annotations

import os as os
import stat as stat
import threading as threading
from collections.abc import Callable as Callable
from collections.abc import Mapping as Mapping
from concurrent.futures import (
    ThreadPoolExecutor as ThreadPoolExecutor,
)
from concurrent.futures import (
    as_completed as as_completed,
)
from dataclasses import replace as replace
from pathlib import Path as Path
from typing import Any as Any

from collector.download_index import (  # noqa: F401
    _DOWNLOAD_INDEX_LOCK as _DOWNLOAD_INDEX_LOCK,
)
from collector.download_index import (  # noqa: F401
    IndexMissing as IndexMissing,
)
from collector.download_index import (  # noqa: F401
    bundle_ref_map as bundle_ref_map,
)
from collector.download_index import (  # noqa: F401
    latest_download_index as latest_download_index,
)
from collector.download_index import (  # noqa: F401
    merge_bundle_measurements as merge_bundle_measurements,
)
from collector.download_index import (  # noqa: F401
    merge_index_measurements as merge_index_measurements,
)
from collector.download_index import (  # noqa: F401
    read_download_index as read_download_index,
)
from collector.download_index import (  # noqa: F401
    write_back_bundle_refs as write_back_bundle_refs,
)
from collector.fetch import fetch_bundle as fetch_bundle
from collector.fetch import no_proxy_opener as no_proxy_opener
from collector.pipeline.download import (  # noqa: F401
    _DOWNLOAD_LOCAL as _DOWNLOAD_LOCAL,
)
from collector.pipeline.download import (  # noqa: F401
    _download_bundles as _download_bundles,
)
from collector.pipeline.download import (  # noqa: F401
    _fetch_bundle_bytes as _fetch_bundle_bytes,
)
from collector.pipeline.errors import DuplicateKeys as DuplicateKeys
from collector.pipeline.export import (  # noqa: F401
    _export_batch as _export_batch,
)
from collector.pipeline.export import (  # noqa: F401
    _export_selected as _export_selected,
)
from collector.pipeline.export import (  # noqa: F401
    _export_selected_streaming as _export_selected_streaming,
)
from collector.pipeline.progress import (  # noqa: F401
    _notify as _notify,
)
from collector.pipeline.progress import (  # noqa: F401
    _raise_if_cancelled as _raise_if_cancelled,
)
from collector.pipeline.reuse import (  # noqa: F401
    _assemble_entries as _assemble_entries,
)
from collector.pipeline.reuse import (  # noqa: F401
    _ensure_unique_keys as _ensure_unique_keys,
)
from collector.pipeline.reuse import (  # noqa: F401
    _library_file_present as _library_file_present,
)
from collector.pipeline.reuse import (  # noqa: F401
    _refresh_kinds as _refresh_kinds,
)
from collector.pipeline.reuse import (  # noqa: F401
    _refresh_roles as _refresh_roles,
)
from collector.pipeline.reuse import (  # noqa: F401
    _reusable_entries as _reusable_entries,
)
from collector.pipeline.reuse import (  # noqa: F401
    _reuse_old_entries as _reuse_old_entries,
)
from collector.unity import ExportResult as ExportResult
from collector.unity import export_entries as export_entries
from core.fsutil import atomic_write_json as atomic_write_json  # noqa: F401
from core.library.paths import normalize_relative as normalize_relative  # noqa: F401
from core.library.schema import (  # noqa: F401
    GenerationIndex as GenerationIndex,
)
from core.library.schema import (  # noqa: F401
    IndexEntry as IndexEntry,
)
from core.library.schema import (  # noqa: F401
    LibraryFile as LibraryFile,
)
from core.library.schema import (  # noqa: F401
    SourceRef as SourceRef,
)
from core.library.writer import GenerationWriter as GenerationWriter  # noqa: F401
