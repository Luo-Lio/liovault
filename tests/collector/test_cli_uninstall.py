"""``dsv uninstall`` 子命令用例。

覆盖:不带 ``--yes`` 只打印计划并以 2 退出(一个字节都不删)、带 ``--yes`` 真删、
未安装以 1 退出、库目录不存在以 1 退出。
"""

import json

import pytest

from collector import cli
from core.library import schema
from core.library.writer import GenerationWriter


def _publish(root, game: str, gen_id: str) -> None:
    """造一个代际并激活(与 dsv collect 的落盘结构一致)。

    Args:
        root: 库根目录。
        game: 游戏 id。
        gen_id: 代际 id。

    Returns:
        None
    """
    writer = GenerationWriter(root, game, gen_id)
    file = writer.add_file("bg", "texture", f"{gen_id}.png", b"data")
    writer.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry(f"k-{gen_id}", "bg", "grp", [], [file], [], [], True, {})],
    )
    assert writer.verify_staging().ok
    writer.publish()


def _manifest_ids(root) -> list[str]:
    """清单里的游戏 id。

    Args:
        root: 库根目录。

    Returns:
        list[str]: 游戏 id 列表。
    """
    doc = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return [item["id"] for item in doc["games"]]


@pytest.fixture
def library(tmp_path):
    """含 ``tskx`` g0001 与派生目录的库根。

    Args:
        tmp_path: pytest 临时目录。

    Returns:
        Path: 库根目录。
    """
    root = tmp_path / "library-root"
    root.mkdir()
    _publish(root, "tskx", "g0001")
    derived = root / "derived" / "tskx" / "g0001"
    derived.mkdir(parents=True)
    (derived / "catalog.json").write_text("{}", encoding="utf-8")
    return root


def test_without_yes_only_prints_safe_plan(library, capsys):
    """不带 --yes:退出码 2,报告清理数量但不暴露版本编号或内部目录。"""
    assert cli.main(["uninstall", "--game", "tskx", "--library", str(library)]) == 2

    out = capsys.readouterr()
    assert "游戏 tskx" in out.out
    assert "待删除 2 个目录" in out.out
    assert "generations/" not in out.out
    assert "derived/" not in out.out
    assert "g0001" not in out.out
    assert "--yes" in out.err
    assert (library / "tskx").is_dir()
    assert _manifest_ids(library) == ["tskx"]


def test_with_yes_uninstalls(library, capsys):
    """带 --yes:退出码 0,代际与派生目录消失,清单条目摘除。"""
    assert cli.main(
        ["uninstall", "--game", "tskx", "--library", str(library), "--yes"]
    ) == 0

    out = capsys.readouterr()
    assert "完成:已删除 2 个目录" in out.out
    assert not (library / "tskx").exists()
    assert not (library / "derived" / "tskx").exists()
    assert _manifest_ids(library) == []


def test_not_installed_exits_1(library, capsys):
    """清单里没有该游戏:退出码 1,原因写清,数据不动。"""
    assert cli.main(
        ["uninstall", "--game", "aoharu", "--library", str(library), "--yes"]
    ) == 1
    assert "未安装" in capsys.readouterr().err
    assert _manifest_ids(library) == ["tskx"]


def test_missing_library_exits_1(tmp_path, capsys):
    """库目录不存在:退出码 1,不顺手把目录建出来。"""
    target = tmp_path / "nope"
    assert cli.main(["uninstall", "--game", "tskx", "--library", str(target)]) == 1
    assert "库目录不存在" in capsys.readouterr().err
    assert not target.exists()
