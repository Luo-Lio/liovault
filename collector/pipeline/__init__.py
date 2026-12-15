"""下载清单驱动的事务化采集流水线。"""

from collector.download_index import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _DOWNLOAD_INDEX_LOCK,
    IndexMissing,
    bundle_ref_map,
    latest_download_index,
    merge_bundle_measurements,
    merge_index_measurements,
    read_download_index,
    write_back_bundle_refs,
)
from collector.pipeline import derived as _derived_module
from collector.pipeline import download as _download_module
from collector.pipeline import export as _export_module
from collector.pipeline import io as _io_module
from collector.pipeline import model as _model_module
from collector.pipeline import overlay as _overlay_module
from collector.pipeline import publish as _publish_module
from collector.pipeline import reuse as _reuse_module
from collector.pipeline import run as _run_module
from collector.pipeline.derived import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _stage_derived,
    _validate_derived_payloads,
)
from collector.pipeline.download import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _DOWNLOAD_LOCAL,
    _download_bundles,
    _fetch_bundle_bytes,
)
from collector.pipeline.errors import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    AssetVersionDriftError,
    Cancelled,
    CorruptGenerationError,
    DuplicateKeys,
    ExportIncomplete,
)
from collector.pipeline.export import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _export_batch,
    _export_selected,
    _export_selected_streaming,
)
from collector.pipeline.generation import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _active_generation,
    _load_generation_index,
)
from collector.pipeline.modules import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _resolve_module,
    _supports_keyword,
)
from collector.pipeline.overlay import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _read_view_overlay,
    _retarget_view_overlay,
    _view_overlay_path,
    _write_view_overlay,
    publish_overlay_patch,
)
from collector.pipeline.progress import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _PHASE_BANDS,
    ProgressEvent,
    _notify,
    _overall_percent,
    _raise_if_cancelled,
)
from collector.pipeline.reuse import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _assemble_entries,
    _ensure_unique_keys,
    _library_file_present,
    _refresh_kinds,
    _refresh_roles,
    _reusable_entries,
    _reuse_old_entries,
)
from collector.pipeline.run import _collect_unlocked, collect  # noqa: F401 - 兼容旧导入路径
from collector.pipeline.scope import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    Scope,
    ScopeAlternative,
    _is_full_scope,
    _quality_matches,
    _select_entries,
)
from collector.pipeline.source import (  # noqa: F401 - 保持旧 collector.pipeline 导入面
    _STRICT_SOURCE_MODES,
    _source_from_doc,
    _validate_source_identity,
)
from core.fsutil import atomic_write_json  # noqa: F401 - 保持旧导入面
from core.library.verify import verify_generation  # noqa: F401 - 兼容旧导入路径

_read_download_index = read_download_index
_bundle_ref_map = bundle_ref_map
_latest_download_index = latest_download_index
_write_back_bundle_refs = write_back_bundle_refs


def __getattr__(name: str):
    """把内部名字转发到拆出的模块,保持旧 ``collector.pipeline`` 导入面。"""
    for module in (
        _io_module,
        _model_module,
        _derived_module,
        _overlay_module,
        _publish_module,
        _run_module,
        _download_module,
        _export_module,
        _reuse_module,
    ):
        try:
            return getattr(module, name)
        except AttributeError:
            continue
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
