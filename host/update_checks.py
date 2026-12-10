"""更新 provider 的 host 侧元数据辅助。

游戏专属的更新范围、轻量 payload 与版本检查已下沉到
``games/<id>/update_provider.py``；这里只保留下载清单读取与旧调用名的转发。
``default_index_path`` 与 ``default_catalog_cache_root`` 保留为本模块属性，
供测试用 monkeypatch 重定向单款游戏的路径。
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from core.game_update_contract import (
    read_manifest_rules_version,
    read_manifest_version,
)
from core.paths import (
    default_catalog_cache_root as default_catalog_cache_root,
)
from core.paths import default_index_path
from core.registry import load_update_providers


def _default_games_root() -> Path:
    """返回仓库内的 ``games/`` 目录，供旧调用名使用。"""
    return Path(__file__).resolve().parents[1] / "games"


def _download_manifest_version(game: str) -> str:
    """读取下载清单声明的资源版本；缺失或不可读时返回空串。"""
    return read_manifest_version(default_index_path(game))


def _download_manifest_rules_version(game: str) -> int | None:
    """读取下载清单声明的投影规则版本；缺失或不可读时返回 ``None``。"""
    return read_manifest_rules_version(default_index_path(game))


def light_update_payload(game: str) -> dict[str, Any]:
    """返回游戏基础资料更新所需的任务字段（兼容旧调用）。"""
    provider = load_update_providers(_default_games_root()).get(game)
    if provider is None:
        raise KeyError(game)
    return copy.deepcopy(dict(provider.light_payload))


def default_manifest_cdn(game: str) -> str:
    """返回清单刷新的默认 CDN（兼容旧调用）。"""
    provider = load_update_providers(_default_games_root()).get(game)
    return provider.default_manifest_cdn() if provider is not None else ""
