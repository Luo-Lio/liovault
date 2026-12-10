"""兼容门面：转出采集流水线模型、校验与辅助函数。"""

# ruff: noqa: RUF100

from __future__ import annotations

import inspect as inspect
import json as json
import re as re
from collections.abc import Mapping as Mapping
from dataclasses import dataclass as dataclass
from dataclasses import field as field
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
from collector.pipeline.derived import (  # noqa: F401
    _stage_derived as _stage_derived,
)
from collector.pipeline.derived import (  # noqa: F401
    _validate_derived_payloads as _validate_derived_payloads,
)
from collector.pipeline.errors import (  # noqa: F401
    AssetVersionDriftError as AssetVersionDriftError,
)
from collector.pipeline.errors import (  # noqa: F401
    Cancelled as Cancelled,
)
from collector.pipeline.errors import (  # noqa: F401
    CorruptGenerationError as CorruptGenerationError,
)
from collector.pipeline.errors import (  # noqa: F401
    DuplicateKeys as DuplicateKeys,
)
from collector.pipeline.errors import (  # noqa: F401
    ExportIncomplete as ExportIncomplete,
)
from collector.pipeline.generation import (  # noqa: F401
    _active_generation as _active_generation,
)
from collector.pipeline.generation import (  # noqa: F401
    _load_generation_index as _load_generation_index,
)
from collector.pipeline.modules import (  # noqa: F401
    _resolve_module as _resolve_module,
)
from collector.pipeline.modules import (  # noqa: F401
    _supports_keyword as _supports_keyword,
)
from collector.pipeline.progress import (  # noqa: F401
    _PHASE_BANDS as _PHASE_BANDS,
)
from collector.pipeline.progress import (  # noqa: F401
    ProgressEvent as ProgressEvent,
)
from collector.pipeline.progress import (  # noqa: F401
    _notify as _notify,
)
from collector.pipeline.progress import (  # noqa: F401
    _overall_percent as _overall_percent,
)
from collector.pipeline.progress import (  # noqa: F401
    _raise_if_cancelled as _raise_if_cancelled,
)
from collector.pipeline.scope import (  # noqa: F401
    Scope as Scope,
)
from collector.pipeline.scope import (  # noqa: F401
    _is_full_scope as _is_full_scope,
)
from collector.pipeline.scope import (  # noqa: F401
    _quality_matches as _quality_matches,
)
from collector.pipeline.scope import (  # noqa: F401
    _select_entries as _select_entries,
)
from collector.pipeline.source import (  # noqa: F401
    _STRICT_SOURCE_MODES as _STRICT_SOURCE_MODES,
)
from collector.pipeline.source import (  # noqa: F401
    _source_from_doc as _source_from_doc,
)
from collector.pipeline.source import (  # noqa: F401
    _validate_source_identity as _validate_source_identity,
)
from core.fsutil import atomic_write_json as atomic_write_json  # noqa: F401
from core.library import manifest as manifest  # noqa: F401
from core.library.layout import (  # noqa: F401
    active_game_root as active_game_root,
)
from core.library.layout import (  # noqa: F401
    active_index_path as active_index_path,
)
from core.library.manifest import GENERATIONS_DIR as GENERATIONS_DIR  # noqa: F401
from core.library.manifest import INDEX_NAME as INDEX_NAME  # noqa: F401
from core.library.paths import normalize_relative as normalize_relative  # noqa: F401
from core.library.schema import (  # noqa: F401
    GenerationIndex as GenerationIndex,
)
from core.library.schema import (  # noqa: F401
    LibraryFile as LibraryFile,
)
from core.library.schema import (  # noqa: F401
    SourceRef as SourceRef,
)
from core.library.writer import GenerationWriter as GenerationWriter  # noqa: F401
from core.registry import load_game_modules as load_game_modules  # noqa: F401

_read_download_index = read_download_index
_bundle_ref_map = bundle_ref_map
_latest_download_index = latest_download_index
_write_back_bundle_refs = write_back_bundle_refs
