"""CLI 缓存语义护栏:钉死 index/collect 两个 ``--cache`` 的默认值与磁盘布局差异。

背景(2026-10-15 实测坐实):``index`` 曾与 ``collect`` 共用 bundle 缓存默认值,
而 ``fetch_snapshot`` 内部还会再拼 ``catalog/``,导致把 ``--cache`` 写成
``data/cache/tskx/catalog`` 时文件落到 ``data/cache/tskx/catalog/catalog/`` 而不命中缓存、
静默联网。本文件用 monkeypatch 拦截实参,**不联网、不真采集**。
"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from collector import cli, paths
from collector.paths import (
    default_cache_dir,
    default_catalog_cache_root,
    default_index_path,
    default_report_path,
    default_vendor_root,
    resource_root,
)
from core import paths as core_paths


class _StubModule:
    """假游戏模块:记录 ``fetch_snapshot`` 实参,其余方法返回最小可用值。"""

    CDN = "https://example.invalid/"

    def __init__(self, record: dict) -> None:
        """保存实参记录容器。

        Args:
            record: 用于回传 ``fetch_snapshot`` 收到的 ``cache_dir``。
        """
        self._record = record

    def fetch_snapshot(self, cdn, cache_dir, opener, refresh=False):
        """记录 cache 实参并返回空快照,不触网。

        Args:
            cdn: CDN 根地址(仅记录用途,未使用)。
            cache_dir: 待断言透传的缓存实参。
            opener: 注入 opener(未使用)。
            refresh: 是否绕过缓存直拉(未使用;签名对齐真实模块)。

        Returns:
            dict: 最小可用的空快照。
        """
        self._record["cache_dir"] = cache_dir
        return {"main_bytes": b"{}", "sound_bytes": b"", "hash_text": "",
                "urls": {}, "sizes": {}}

    def asset_version(self, main_bytes, sound_bytes):
        """返回固定版本串(接线用例不关心真实派生)。

        Args:
            main_bytes: 主清单字节(未使用)。
            sound_bytes: 声音清单字节(未使用)。

        Returns:
            str: 固定值 ``"stub"``。
        """
        return "stub"

    def parse_catalogs(self, main_bytes, sound_bytes):
        """返回空目录表,避免解析真实清单。

        Args:
            main_bytes: 主清单字节(未使用)。
            sound_bytes: 声音清单字节(未使用)。

        Returns:
            SimpleNamespace: ``keys`` 为空的合并视图。
        """
        return SimpleNamespace(keys=[])

    def plan_for_keys(self, catalog, keys):
        """返回空下载计划。

        Args:
            catalog: 合并目录视图(未使用)。
            keys: 待规划键(未使用)。

        Returns:
            SimpleNamespace: ``skipped`` 为 0 的计划。
        """
        return SimpleNamespace(skipped=0)

    def build_download_manifest(self, snapshot, plan, skipped):
        """返回最小可序列化的下载清单文档。

        Args:
            snapshot: 双清单快照(未使用)。
            plan: 下载计划(未使用)。
            skipped: 跳过键数(未使用)。

        Returns:
            dict: 可被 json.dumps 的骨架文档。
        """
        return {"schema": 1, "game": "tskx", "entries": []}


def _stub_collect(record: dict):
    """构造记录 ``cache_dir`` 实参的假 ``collect``。

    Args:
        record: 用于回传 ``collect`` 收到的 ``cache_dir``。

    Returns:
        callable: 签名与 :func:`collector.pipeline.collect` 前六个位置参数一致的假函数。
    """

    def fake_collect(library_root, game_id, scope, cdn, cache_dir, index_path, **kwargs):
        """记录 cache 实参并返回假代际索引。

        Args:
            library_root: 资源库根(未使用)。
            game_id: 游戏 id(未使用)。
            scope: 采集范围(未使用)。
            cdn: CDN 根(未使用)。
            cache_dir: 待断言透传的缓存实参。
            index_path: 下载清单路径(未使用)。
            **kwargs: 其余关键字参数(未使用)。

        Returns:
            SimpleNamespace: 含 ``generation`` 的假索引。
        """
        record["cache_dir"] = cache_dir
        record["cdn"] = cdn
        record["scope"] = scope
        record["module"] = kwargs.get("module")
        record["report_path"] = kwargs.get("report_path")
        return SimpleNamespace(generation="g0001")

    return fake_collect


def _subcommand_help(capsys, argv: list[str]) -> str:
    """执行 ``--help`` 并返回其标准输出。

    Args:
        capsys: pytest 输出捕获夹具。
        argv: 传给 :func:`collector.cli.main` 的参数序列。

    Returns:
        str: argparse 打印的帮助文本。
    """
    with pytest.raises(SystemExit) as excinfo:
        cli.main(argv)
    assert excinfo.value.code == 0
    return capsys.readouterr().out


def test_migrate_library_to_flat_requires_explicit_game(tmp_path, capsys, monkeypatch):
    """活树迁移必须显式提供插件游戏 ID。"""
    monkeypatch.setattr(cli, "_plugin_manager", lambda dev_dirs=(): None)
    help_text = _subcommand_help(capsys, ["migrate-library", "--help"])
    assert "--to-flat 时必填" in help_text

    result = cli.main([
        "migrate-library", "--to-flat", "--library-root", str(tmp_path),
    ])

    assert result == 1
    assert "--to-flat 必须显式指定 --game" in capsys.readouterr().err


def test_default_cache_and_catalog_root_are_distinct():
    """两个默认值语义不同:相等即代表 index 会错误共用 bundle 缓存目录。"""
    assert default_cache_dir("tskx") != default_catalog_cache_root("tskx")


@pytest.mark.skipif(paths._is_frozen(), reason="冻结态可写根为 cwd,仓库布局断言不适用")
def test_cache_layout_pinned_to_workspace_data_cache(monkeypatch):
    """布局钉死:未设 ``DSV_DATA_ROOT`` 时缓存按游戏分目录,位于发布目录同级的 data/cache/<game>。"""
    monkeypatch.delenv("DSV_DATA_ROOT", raising=False)
    root = resource_root()
    assert default_cache_dir("tskx") == root.parent / "data" / "cache" / "tskx" / "bundle"
    assert default_catalog_cache_root("tskx") == root.parent / "data" / "cache" / "tskx"
    assert default_catalog_cache_root("tskx") / "catalog" == root.parent / "data" / "cache" / "tskx" / "catalog"


def test_default_paths_are_game_scoped():
    """默认缓存、清单与报告按显式传入的游戏 ID 分目录。"""

    assert default_index_path("dotabyss").parent.name == "dotabyss"
    assert default_index_path("dotabyss").name == "dotabyss.download.json"
    assert default_index_path("dotabyss") != default_index_path("tskx")
    assert default_cache_dir("dotabyss") == default_catalog_cache_root("dotabyss") / "bundle"
    assert default_cache_dir("dotabyss") != default_cache_dir("tskx")
    assert default_report_path("dotabyss").parent.name == "dotabyss"
    assert default_report_path("dotabyss").name == "coverage.json"
    assert default_report_path("dotabyss") != default_report_path("tskx")


def test_default_paths_reject_unsafe_game_ids():
    """游戏 id 会被拼进目录名,路径分隔符、``.`` 与 ``..`` 一律拒绝。"""
    for bad in ("", ".", "..", "a/b", "a\\b", "../x", "tskx/../dotabyss"):
        with pytest.raises(ValueError):
            default_index_path(bad)
        with pytest.raises(ValueError):
            default_cache_dir(bad)
        with pytest.raises(ValueError):
            default_report_path(bad)


def test_resolve_data_paths_uses_game_scoped_defaults():
    """``index``/``collect`` 的缺省缓存、清单与报告按 ``--game`` 解析,不再写死 TSKX。"""
    args = SimpleNamespace(game="dotabyss", cache=None, index=None, report=None)
    cli._resolve_data_paths(args, catalog_root=False)
    assert args.cache == default_cache_dir("dotabyss")
    assert args.index == default_index_path("dotabyss")
    assert args.report == default_report_path("dotabyss")

    args = SimpleNamespace(game="dotabyss", cache=None, index=None)
    cli._resolve_data_paths(args, catalog_root=True)
    assert args.cache == default_catalog_cache_root("dotabyss")


def test_resolve_data_paths_keeps_explicit_values(tmp_path):
    """显式 ``--cache``/``--index``/``--report`` 原样保留,不被游戏缺省值覆盖。"""
    cache, index, report = tmp_path / "cache", tmp_path / "i.json", tmp_path / "r.json"
    args = SimpleNamespace(game="tskx", cache=cache, index=index, report=report)
    cli._resolve_data_paths(args, catalog_root=True)
    assert args.cache == cache and args.index == index and args.report == report


def test_vendor_root_is_sibling_in_source_mode(monkeypatch):
    """源码模式的 vendor 与发布目录同级。"""
    monkeypatch.setattr(core_paths, "_is_frozen", lambda: False)
    assert default_vendor_root() == resource_root().parent / "vendor"


def test_vendor_root_uses_working_directory_when_frozen(tmp_path, monkeypatch):
    """冻结模式没有内置 vendor 时从启动目录读取。"""
    monkeypatch.setattr(core_paths, "_is_frozen", lambda: True)
    monkeypatch.setattr(core_paths, "resource_root", lambda: tmp_path / "meipass")
    monkeypatch.chdir(tmp_path)
    assert default_vendor_root() == tmp_path / "vendor"


def test_vendor_root_prefers_bundled_when_frozen(tmp_path, monkeypatch):
    """冻结包内置 vendor 优先于启动目录的外部副本。"""
    monkeypatch.setattr(core_paths, "_is_frozen", lambda: True)
    meipass = tmp_path / "meipass"
    (meipass / "vendor" / "spine").mkdir(parents=True)
    monkeypatch.setattr(core_paths, "resource_root", lambda: meipass)
    (tmp_path / "vendor").mkdir()
    monkeypatch.chdir(tmp_path)
    assert default_vendor_root() == meipass / "vendor"


def test_vendor_root_prefers_bundled_in_source_tree(tmp_path, monkeypatch):
    """源码包把 vendor 放在发布根下时优先取它。"""
    monkeypatch.setattr(core_paths, "_is_frozen", lambda: False)
    publish_root = tmp_path / "LioVault"
    (publish_root / "vendor").mkdir(parents=True)
    monkeypatch.setattr(core_paths, "resource_root", lambda: publish_root)
    assert default_vendor_root() == publish_root / "vendor"


def test_index_passes_explicit_cache_through(tmp_path, monkeypatch):
    """接线:显式 ``index --cache`` 必须原样传给 ``fetch_snapshot``。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    cache = tmp_path / "my-cache"
    assert cli.main(["index", "--game", "tskx", "--cache", str(cache), "--index", str(tmp_path / "i.json")]) == 0
    assert record["cache_dir"] == cache


def test_index_default_cache_is_catalog_root(tmp_path, monkeypatch):
    """接线:省略 ``--cache`` 时传给 ``fetch_snapshot`` 的是清单缓存根默认值。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    assert cli.main(["index", "--game", "tskx", "--index", str(tmp_path / "i.json")]) == 0
    assert record["cache_dir"] == default_catalog_cache_root("tskx")
    # 拼一层 catalog/ 后仍落在当前生效的可写数据根下(测试里由 DSV_DATA_ROOT 隔离)。
    data_root = Path(os.environ["DSV_DATA_ROOT"])
    assert record["cache_dir"] / "catalog" == data_root / "data" / "cache" / "tskx" / "catalog"


def test_collect_passes_explicit_cache_through(tmp_path, monkeypatch):
    """接线:显式 ``collect --cache`` 必须原样传给 ``collect`` 的 ``cache_dir``。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    cache = tmp_path / "my-cache"
    assert cli.main(["collect", "--game", "tskx", "--cache", str(cache), "--library", str(tmp_path),
                     "--index", str(tmp_path / "i.json")]) == 0
    assert record["cache_dir"] == cache


def test_collect_output_hides_generation_id(tmp_path, monkeypatch, capsys):
    """采集 CLI 只报告完成状态,不把内部代际编号打印给用户。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))

    assert cli.main([
        "collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json"),
    ]) == 0

    output = capsys.readouterr().out
    assert "采集完成" in output
    assert "g0001" not in output


def test_main_redacts_internal_version_paths_in_errors(monkeypatch, capsys):
    """CLI 异常边界脱敏版本编号与代际目录路径。"""
    def fail(_args):
        raise RuntimeError("读取 generations/tskx/g0052/index.json 失败")

    monkeypatch.setattr(cli, "_verify", fail)

    assert cli.main(["verify", "--game", "tskx", "--library", "unused"]) == 1

    output = capsys.readouterr().err
    assert "g0052" not in output
    assert "generations/" not in output


def test_collect_default_cache_is_bundle_dir(tmp_path, monkeypatch):
    """接线:省略 ``--cache`` 时传给 ``collect`` 的是 bundle 缓存目录默认值。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main(["collect", "--game", "tskx", "--library", str(tmp_path),
                     "--index", str(tmp_path / "i.json")]) == 0
    assert record["cache_dir"] == default_cache_dir("tskx")


def test_collect_default_report_is_game_scoped(tmp_path, monkeypatch):
    """接线:省略 ``--report`` 时报告落到 data/reports/<game>/coverage.json。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main(["collect", "--game", "tskx", "--library", str(tmp_path),
                     "--index", str(tmp_path / "i.json")]) == 0
    assert record["report_path"] == default_report_path("tskx")


def test_collect_kind_accepts_multiple_values_with_other_scope_filters(tmp_path, monkeypatch):
    """``--kind`` 可重复取多个值,并与组段范围共存。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main([
        "collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json"),
        "--group", "g1", "--section", "adventure", "--kind", "story", "bg",
    ]) == 0
    assert record["scope"].groups == ["g1"]
    assert record["scope"].sections == ["adventure"]
    assert record["scope"].kinds == ["story", "bg"]


def test_collect_without_kind_keeps_empty_kind_scope(tmp_path, monkeypatch):
    """省略 ``--kind`` 时 Scope.kinds 为空,保持原有 CLI 行为。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main([
        "collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json"),
    ]) == 0
    assert record["scope"].kinds == []


def test_collect_prefix_accepts_multiple_values_with_other_scope_filters(tmp_path, monkeypatch):
    """``--prefix`` 可重复、同一次也可给多个值,并与组段 kind 范围共存。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main([
        "collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json"),
        "--group", "g1", "--section", "sound", "--kind", "voice",
        "--prefix", "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
        "--prefix", "Assets/AssetBundles/Stills/st_1001001/",
        "Assets/AssetBundles/Characters/HighQuality/adult/ch_1001001/",
    ]) == 0
    assert record["scope"].prefixes == (
        "Assets/AssetBundles/Sound/Voice/ImportChara/1001001/",
        "Assets/AssetBundles/Stills/st_1001001/",
        "Assets/AssetBundles/Characters/HighQuality/adult/ch_1001001/",
    )
    assert record["scope"].kinds == ["voice"]


def test_collect_without_prefix_keeps_empty_prefix_scope(tmp_path, monkeypatch):
    """省略 ``--prefix`` 时 Scope.prefixes 为空元组(不收窄)。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))
    assert cli.main([
        "collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json"),
    ]) == 0
    assert record["scope"].prefixes == ()


def test_official_flag_requires_game_cli(tmp_path, monkeypatch, capsys):
    """没有 index 维护能力的游戏拒绝 DOTABYSS 专属取源开关。"""
    record: dict = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    result = cli.main([
        "index", "--game", "tskx", "--official", "--index", str(tmp_path / "index.json"),
    ])

    assert result == 1
    assert "不支持 --offline-snapshot/--official" in capsys.readouterr().err


def test_regular_game_collect_keeps_safe_legacy_default_scope(tmp_path, monkeypatch):
    """新增 DOTABYSS 全量默认不得改变普通游戏的保守默认范围。"""
    record = {}
    monkeypatch.setattr(cli, "_module", lambda game: _StubModule(record))
    monkeypatch.setattr(cli, "collect", _stub_collect(record))

    result = cli.main(["collect", "--game", "tskx", "--library", str(tmp_path), "--index", str(tmp_path / "i.json")])

    assert result == 0
    assert record["scope"].limit == 1
    assert record["scope"].quality == "HighQuality"
    assert record["scope"].layer == "general"








def test_collect_help_explains_prefix_union_and_intersection(capsys):
    """collect 帮助说明前缀之间取并集、与组段 kind 取交集。"""
    collect_help = _subcommand_help(capsys, ["collect", "--help"])
    assert "--prefix" in collect_help
    assert "取并集" in collect_help
    assert "取交集" in collect_help


def test_help_texts_distinguish_the_two_cache_meanings(capsys):
    """帮助文本必须让两个 ``--cache`` 的差异一眼可见,且互不串味。"""
    index_help = _subcommand_help(capsys, ["index", "--help"])
    collect_help = _subcommand_help(capsys, ["collect", "--help"])
    assert "清单/导出缓存根" in index_help
    assert "<cache>/catalog/" in index_help
    assert "<cache>/client/" in index_help
    assert "bundle 缓存目录" in collect_help
    assert "<cache>/<name>.bundle" in collect_help
    assert "bundle 缓存目录" not in index_help
    assert "导出缓存根" not in collect_help


def test_collect_help_explains_kind_narrowing(capsys):
    """collect 帮助明确说明 kind 是可组合的收窄条件。"""
    collect_help = _subcommand_help(capsys, ["collect", "--help"])
    assert "按 kind 收窄" in collect_help
    assert "--section/--group" in collect_help
