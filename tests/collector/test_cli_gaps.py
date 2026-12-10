"""``dsv gaps`` 子命令用例。

覆盖:报告落到默认/指定路径且内容可读、终端汇总、没有缺口时的措辞、
缓存目录缺失以 1 退出、``--compare`` 的增减输出与三类失败(基线读不出、
基线不是 JSON、跨游戏比较)。

包读取器统一替成假实现:命令行只负责接线,不该为了跑一条用例去解析真包。
"""

import json

import pytest

from collector import cli, unity
from core.library import manifest
from core.library.gaps import BundleScan
from core.library.schema import Manifest, ManifestGame


def _library(root, game: str = "tskx", gen: str = "g0001") -> None:
    """造一个激活代际:一条缺口条目(规则漏采)、一条完整条目。

    依赖包 ``a.bundle`` 的扫描结果由各用例通过 :func:`_patch_reader` 决定。

    Args:
        root: 库根目录。
        game: 游戏 id。
        gen: 代际 id。

    Returns:
        None
    """
    gen_dir = root / "generations" / game / gen
    gen_dir.mkdir(parents=True)
    entries = [
        {
            "key": "Assets/Res/EM_001/chara.asset",
            "kind": "chara",
            "group": "grp",
            "tags": [],
            "files": [],
            "source_bundles": [{"name": "a.bundle", "sha256": ""}],
            "depends_on": [],
            "complete": False,
            "ext": {},
            "closure_issues": [],
        },
        {
            "key": "Assets/Res/EM_002/bg.asset",
            "kind": "bg",
            "group": "grp",
            "tags": [],
            "files": [],
            "source_bundles": [{"name": "a.bundle", "sha256": ""}],
            "depends_on": [],
            "complete": True,
            "ext": {},
            "closure_issues": [],
        },
    ]
    (gen_dir / "index.json").write_text(
        json.dumps({"game": game, "generation": gen, "entries": entries}, ensure_ascii=False),
        encoding="utf-8",
    )
    manifest.write_manifest_atomic(
        root,
        Manifest(
            1,
            "0.0.0",
            "2026-11-03T00:00:00Z",
            [ManifestGame(game, gen, f"generations/{game}/{gen}", "v1", 2, False)],
        ),
    )


def _patch_reader(monkeypatch, scan: BundleScan) -> None:
    """把 ``collector.unity.read_bundle`` 替成返回固定扫描结果的假实现。

    Args:
        monkeypatch: pytest 的 monkeypatch。
        scan: 任何包都返回这个结果。

    Returns:
        None
    """
    monkeypatch.setattr(unity, "read_bundle", lambda path, stems=frozenset(): scan)


@pytest.fixture
def library(tmp_path):
    """含 ``tskx`` g0001 的库根(缺口 1 条)。

    Args:
        tmp_path: pytest 临时目录。

    Returns:
        Path: 库根目录。
    """
    root = tmp_path / "library-root"
    root.mkdir()
    _library(root)
    return root


def test_gaps_writes_report_and_prints_summary(library, tmp_path, monkeypatch, capsys):
    """默认落 data/reports/<game>/gap-attribution.json,终端给归因分布。"""
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    out = tmp_path / "reports" / "gap-attribution.json"

    rc = cli.main(
        [
            "gaps",
            "--game", "tskx",
            "--library", str(library),
            "--cache", str(cache),
            "--out", str(out),
        ]
    )

    assert rc == 0
    printed = capsys.readouterr().out
    assert "g0001" not in printed
    assert "条目 2,完整 1,缺口 1(50.0%)" in printed
    assert "rule-gap" in printed
    assert "规则漏采" in printed
    assert "chara 1" in printed
    assert f"报告: {out}" in printed

    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["game"] == "tskx"
    assert report["generation"] == "g0001"
    assert report["mode"] == "shallow"
    assert report["totals"]["reasons"] == {"rule-gap": 1}
    assert report["inputs"]["bundleDir"] == str(cache)


def test_gaps_defaults_to_report_path(library, tmp_path, monkeypatch):
    """不给 --out 时走缺省报告路径(与覆盖报告同目录、不同文件名)。

    缺省路径依赖 ``data/`` 可写根,不能让它把报告写进真实仓库,所以在这里
    替换成临时目录:本用例要验的是「不给 --out 会用缺省路径」这条接线,
    路径取值本身由 :func:`collector.paths.default_gap_report_path` 负责。
    """
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    expected = tmp_path / "data" / "reports" / "tskx" / "gap-attribution.json"
    monkeypatch.setattr(cli, "default_gap_report_path", lambda game: expected)

    assert cli.main(["gaps", "--game", "tskx", "--library", str(library), "--cache", str(cache)]) == 0

    assert expected.is_file()
    assert json.loads(expected.read_text(encoding="utf-8"))["game"] == "tskx"


def test_deep_mode_is_reflected(library, tmp_path, monkeypatch, capsys):
    """``--deep`` 要真的走到深挖:报告里的 mode 与归因结论都要变。"""
    _patch_reader(
        monkeypatch,
        BundleScan(objects={"chara": ["Texture2D"]}, blobs={"chara": b"\x89PNG"}),
    )
    cache = tmp_path / "bundle"
    cache.mkdir()
    out = tmp_path / "deep.json"

    assert cli.main(
        [
            "gaps",
            "--game", "tskx",
            "--library", str(library),
            "--cache", str(cache),
            "--out", str(out),
            "--deep",
        ]
    ) == 0

    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["mode"] == "deep"
    assert report["totals"]["reasons"] == {"not-captured": 1}
    assert "深挖" in capsys.readouterr().out


def test_no_gaps_says_so(tmp_path, monkeypatch, capsys):
    """全完整时不给归因表,直接说没有缺口(空表会让人以为归因失败)。"""
    root = tmp_path / "library-root"
    root.mkdir()
    gen_dir = root / "generations" / "tskx" / "g0001"
    gen_dir.mkdir(parents=True)
    (gen_dir / "index.json").write_text(
        json.dumps({"game": "tskx", "generation": "g0001", "entries": []}), encoding="utf-8"
    )
    manifest.write_manifest_atomic(
        root,
        Manifest(
            1,
            "0.0.0",
            "2026-11-03T00:00:00Z",
            [ManifestGame("tskx", "g0001", "generations/tskx/g0001", "v1", 0, False)],
        ),
    )
    cache = tmp_path / "bundle"
    cache.mkdir()
    _patch_reader(monkeypatch, BundleScan())

    assert cli.main(
        ["gaps", "--game", "tskx", "--library", str(root), "--cache", str(cache),
         "--out", str(tmp_path / "r.json")]
    ) == 0
    assert "没有缺口" in capsys.readouterr().out


def test_missing_cache_exits_1(library, tmp_path, monkeypatch, capsys):
    """缓存目录不存在:退出码 1,不生成一份「全是下载失败」的假报告。"""
    _patch_reader(monkeypatch, BundleScan())
    target = tmp_path / "nope"
    out = tmp_path / "r.json"

    rc = cli.main(
        ["gaps", "--game", "tskx", "--library", str(library), "--cache", str(target),
         "--out", str(out)]
    )

    assert rc == 1
    assert "缓存目录不存在" in capsys.readouterr().err
    assert not out.exists()


def test_compare_prints_delta(library, tmp_path, monkeypatch, capsys):
    """``--compare`` 打印各归因的增减与合计。"""
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    baseline = tmp_path / "before.json"
    baseline.write_text(
        json.dumps(
            {
                "game": "tskx",
                "generation": "g0000",
                "generatedAt": "2026-11-01T00:00:00Z",
                "mode": "shallow",
                "reasons": {"rule-gap": {"label": "规则漏采", "entries": 3}},
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "after.json"

    rc = cli.main(
        [
            "gaps",
            "--game", "tskx",
            "--library", str(library),
            "--cache", str(cache),
            "--out", str(out),
            "--compare", str(baseline),
        ]
    )

    assert rc == 0
    printed = capsys.readouterr().out
    assert "对比 2026-11-01T00:00:00Z" in printed
    assert "3 → 1" in printed
    assert "-2" in printed
    assert json.loads(out.read_text(encoding="utf-8"))["totals"]["gaps"] == 1


def test_compare_reads_baseline_before_overwriting(library, tmp_path, monkeypatch, capsys):
    """``--compare`` 与 ``--out`` 指同一份文件时,基线必须是**上一次**的内容。

    这是「每天跑一次、跟昨天比」的常规用法:先写会把基线覆盖成本次结果,
    增减恒为 0,对比就废了。
    """
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    target = tmp_path / "gap-attribution.json"
    target.write_text(
        json.dumps(
            {
                "game": "tskx",
                "generation": "g0000",
                "generatedAt": "2026-11-01T00:00:00Z",
                "mode": "shallow",
                "reasons": {"rule-gap": {"entries": 4}},
            }
        ),
        encoding="utf-8",
    )

    rc = cli.main(
        ["gaps", "--game", "tskx", "--library", str(library), "--cache", str(cache),
         "--out", str(target), "--compare", str(target)]
    )

    assert rc == 0
    assert "4 → 1" in capsys.readouterr().out
    assert json.loads(target.read_text(encoding="utf-8"))["totals"]["gaps"] == 1


def test_compare_cross_game_exits_1(library, tmp_path, monkeypatch, capsys):
    """跨游戏基线:退出码 1,报告仍然落盘(本次结果本身是有效的)。"""
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    baseline = tmp_path / "other.json"
    baseline.write_text(json.dumps({"game": "dotabyss", "reasons": {}}), encoding="utf-8")
    out = tmp_path / "after.json"

    rc = cli.main(
        ["gaps", "--game", "tskx", "--library", str(library), "--cache", str(cache),
         "--out", str(out), "--compare", str(baseline)]
    )

    assert rc == 1
    assert "游戏不同" in capsys.readouterr().err
    assert out.is_file()


def test_compare_unreadable_baseline_exits_1(library, tmp_path, monkeypatch, capsys):
    """基线不是合法 JSON:退出码 1,不静默跳过对比。"""
    _patch_reader(monkeypatch, BundleScan(objects={"chara": ["MonoBehaviour"]}))
    cache = tmp_path / "bundle"
    cache.mkdir()
    baseline = tmp_path / "broken.json"
    baseline.write_text("{", encoding="utf-8")

    rc = cli.main(
        ["gaps", "--game", "tskx", "--library", str(library), "--cache", str(cache),
         "--out", str(tmp_path / "after.json"), "--compare", str(baseline)]
    )

    assert rc == 1
    assert "不是合法 JSON" in capsys.readouterr().err
