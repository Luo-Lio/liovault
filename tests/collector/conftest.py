"""采集侧夹具:任务 API 相关 fixture 的公共部分。

夹具覆盖离线依赖、任务装配和安全测试，不启动独立向导服务。

纪律(与离线采集用例一致):**默认不联网**,清单只列本机真实缓存里必然存在的条目;
缓存缺失时由夹具 ``pytest.skip``(不假装跑过)。测试服务一律在 ``yield`` 之后
``stop()``,不留孤儿服务。
"""

import json
import urllib.request
from pathlib import Path

import pytest

from core.library.manifest import read_manifest
from core.library.verify import VerifyReport, verify_generation
from tests.conftest import KNOWN_BUNDLE, _offline_game_module, download_doc


@pytest.fixture(autouse=True)
def _stub_missing_game_module(monkeypatch):
    """采集管线测试未注入模块时使用最小假模块。

    内置游戏已从主程序移除；采集管线测试验证的是下载、导出、合并与发布，
    不应再依赖任何随程序分发的游戏包。显式注入的模块原样返回。
    """
    from collector.pipeline import run as pipeline_run

    monkeypatch.setattr(
        pipeline_run,
        "_resolve_module",
        lambda game_id, injected: injected
        if injected is not None
        else _offline_game_module(),
    )

#: 真实下载清单(data/index/tskx/tskx.download.json)里的 PictureBook 最小样例:
#: 一张图鉴原图 + 一枚徽章。键、组、包名都照抄真实清单,不猜。
PICTUREBOOK_ENTRIES = [
    (
        "Assets/AssetBundles/Sprites/PictureBook/Still/sample.png",
        "sample",
        "d5e70f4dffc9f0b427bca03930f7326f.bundle",
    ),
    (
        "Assets/AssetBundles/Sprites/PictureBook/Emblem/emblem_01.png",
        "emblem_01",
        "d3139596b944191e0c11de63d2ce510b.bundle",
    ),
]

#: PictureBook 条目在下载清单里的固定形状(段/角色/类别与真实清单一致)。
_PICTUREBOOK_KIND = "ui"
_PICTUREBOOK_SECTION = "sprites"
_PICTUREBOOK_ROLE = "texture"


def _picturebook_entry(key: str, group: str, bundle: str) -> dict:
    """构造一条 PictureBook 下载清单条目(形状与 ``download_doc`` 的单条一致)。

    Args:
        key: 资源 location key。
        group: 资源组名。
        bundle: bundle 文件名(需能在缓存目录中命中)。

    Returns:
        dict: 可直接放进清单 ``entries`` 的条目。

    复杂度:
        时间/空间 O(1)。
    """
    return {
        "key": key,
        "kind": _PICTUREBOOK_KIND,
        "section": _PICTUREBOOK_SECTION,
        "group": group,
        "role": _PICTUREBOOK_ROLE,
        "tags": [],
        "bundle_refs": [{"name": bundle, "url": "u", "bytes": 0, "sha256": ""}],
        "depends_on": [],
    }


@pytest.fixture
def offline_deps_with_picturebook(
    tmp_path: Path,
    cache_root: Path,
    offline_opener: urllib.request.OpenerDirector,
) -> dict:
    """返回含 PictureBook 条目的 ``collect(...)`` 离线依赖参数(供 ``**`` 展开)。

    与 ``offline_deps`` 同形(键为 ``opener`` / ``cache_dir`` / ``index_path`` /
    ``report_path``),但清单**同时**含 ``tests/conftest.py`` 的 ``KNOWN_GROUP``
    条目与 :data:`PICTUREBOOK_ENTRIES`(段 ``Sprites/PictureBook/**``)—— 前者让
    ``Scope(groups=[KNOWN_GROUP])`` 一类用例仍可选中,后者供图鉴链路(任务 7)使用。

    清单引用的每个 bundle 都必须在真实缓存里存在,**缺任何一个 → ``pytest.skip``**:
    没有真实缓存时用例会走网络或拿到假字节,两种情况都失去意义。

    Args:
        tmp_path: pytest 的临时目录(放清单与覆盖报告)。
        cache_root: 本机采集缓存根(真实 bundle 缓存)。
        offline_opener: 恒抛 ``URLError`` 的 opener。

    Returns:
        dict: 键为 ``opener`` / ``cache_dir`` / ``index_path`` / ``report_path``。

    Raises:
        pytest.skip.Exception: 本机缓存缺少清单引用的 bundle。
    """
    bundle_cache = cache_root / "bundle"
    referenced = [KNOWN_BUNDLE] + [bundle for _, _, bundle in PICTUREBOOK_ENTRIES]
    missing = sorted(name for name in referenced if not (bundle_cache / name).is_file())
    if missing:
        pytest.skip("本机缓存缺少 bundle:" + ", ".join(missing))

    doc = download_doc()
    doc["entries"].extend(
        _picturebook_entry(key, group, bundle) for key, group, bundle in PICTUREBOOK_ENTRIES
    )
    index_path = tmp_path / "tskx.picturebook.download.json"
    index_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return {
        "opener": offline_opener,
        "cache_dir": bundle_cache,
        "index_path": index_path,
        "report_path": tmp_path / "picturebook-coverage.json",
        "module": _offline_game_module(),
    }


# --- 追加:向导服务夹具 ---------------------------------------------


def _stub_runner(payload: dict, on_progress, should_cancel) -> str:
    """立即返回假代际 id 的 runner(不写盘、不联网)。

    安全矩阵 / payload 校验 / 任务状态用例只需要「任务能真的跑完」,
    不需要真采集;用假 runner 让用例保持离线与确定性。

    Args:
        payload: 任务参数(未使用)。
        on_progress: 进度回调(未使用)。
        should_cancel: 取消谓词(未使用)。

    Returns:
        str: 假代际 id。

    复杂度:
        时间/空间 O(1)。
    """
    return "g9999"


def _library_verify(library_root: Path):
    """构造「校验该库当前激活代际」的 ``verify_fn``(与 CLI 的向导校验同形)。

    Args:
        library_root: 库根目录。

    Returns:
        Callable[[str], VerifyReport]: ``verify(game) -> 报告``;没有该游戏的
        代际时返回带 failures 的报告(不假装通过)。

    复杂度:
        时间 O(index 大小 + 文件字节数),空间 O(单文件大小)。
    """

    def verify(game: str) -> VerifyReport:
        """校验 ``game`` 当前激活代际。

        Args:
            game: 游戏 id。

        Returns:
            VerifyReport: 四字段报告。
        """
        current = read_manifest(library_root)
        item = next((entry for entry in current.games if entry.id == game), None) if current else None
        if item is None:
            return VerifyReport(
                ok=False, checked=0, failures=[f"未找到当前代际: {game}"], warnings=[]
            )
        return verify_generation(library_root, game, item.generation)

    return verify
