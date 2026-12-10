"""下载来源身份校验。"""

from __future__ import annotations

import re
from typing import Any

from core.library.schema import SourceRef

_STRICT_SOURCE_MODES = frozenset({"offline_snapshot", "official_cdn"})


def _validate_source_identity(doc: dict[str, Any], strict: bool) -> SourceRef:
    """读取源身份；严格模块要求已知来源模式、有效资源版本和 SHA-256 摘要。

    Args:
        doc: 下载清单。
        strict: 是否要求 DOTABYSS 一类完整身份。

    Returns:
        SourceRef: 资源版本与 catalog 摘要。

    Raises:
        ValueError: 严格模式下来源模式、源身份或摘要格式非法。

    复杂度:
        时间/空间 O(1)。
    """
    source = _source_from_doc(doc)
    if strict:
        if doc.get("source_mode") not in _STRICT_SOURCE_MODES:
            allowed = "/".join(sorted(_STRICT_SOURCE_MODES))
            raise ValueError(f"严格 DOTABYSS 清单的 source_mode 必须是 {allowed} 之一")
        if not source.asset_version:
            raise ValueError("严格源身份缺少 source_asset_version")
        if not re.fullmatch(r"[a-f0-9]{64}", source.catalog_hash):
            raise ValueError("严格源身份要求 catalog_hash 为 64 位小写 SHA-256")
    return source


def _source_from_doc(doc: dict[str, Any]) -> SourceRef:
    """把下载清单的源身份转换为库索引源身份。

    Args:
        doc: 下载清单对象。

    Returns:
        SourceRef: 资源版本和目录哈希。

    复杂度:
        时间/空间 O(1)。
    """
    return SourceRef(str(doc.get("source_asset_version", "")), str(doc.get("catalog_hash", "")))
