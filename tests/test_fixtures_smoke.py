"""夹具基座自检。

这三个夹具(`tmp_library` / `tmp_library_with_g0001` / `offline_deps`)是后续任务
(取消、增量合并、viewer-ext 回归)的共同地基。若它们本身不成立,后续任务会在
错误的地基上开工,故在此用真实调用把它们钉住。
"""

import pytest

from collector.pipeline import Scope, collect
from core.library import manifest as manifest_mod
from core.library.verify import verify_generation
from tests.conftest import KNOWN_BUNDLE, KNOWN_GROUP
from tests.helpers import list_staging


def test_tmp_library_is_empty(tmp_library):
    """空库根:没有 manifest.json,也没有暂存残留。"""
    assert manifest_mod.read_manifest(tmp_library) is None
    assert list_staging(tmp_library) == []


def test_tmp_library_with_g0001_is_activated_and_verifiable(tmp_library_with_g0001):
    """基线代际:已激活、条目数为 1、可通过完整校验。"""
    m = manifest_mod.read_manifest(tmp_library_with_g0001)
    assert (m.games[0].generation, m.games[0].entry_count, m.games[0].complete) == (
        "g0001",
        1,
        True,
    )
    assert verify_generation(tmp_library_with_g0001, "tskx", "g0001").ok


def test_offline_deps_collects_from_cache_without_network(
    tmp_library, offline_deps, cache_root
):
    """`offline_deps` 能真的跑通一次采集:只读缓存、不联网。

    缓存缺失(新机器/清过缓存)时跳过 —— 与真实数据用例的纪律一致。
    """
    if not (cache_root / "bundle" / KNOWN_BUNDLE).is_file():
        pytest.skip(f"缓存缺少 {KNOWN_BUNDLE},跳过真实采集")
    collect(
        tmp_library,
        "tskx",
        Scope(groups=[KNOWN_GROUP], limit=1),
        "https://example.invalid/",
        **offline_deps,
    )
    m = manifest_mod.read_manifest(tmp_library)
    assert m is not None and m.games[0].entry_count >= 1
    assert verify_generation(tmp_library, "tskx", m.games[0].generation).ok
