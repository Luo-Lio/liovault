"""卸载游戏的库产物用例。

覆盖:计划列出的目录与字节、清单条目摘除、执行后目录消失、其它游戏不受影响、
未安装/无清单/非法 id 一律拒绝、指针先摘再删目录的顺序、目录缺失但条目还在、
删除失败只报实际删掉的目录并记 warning。
"""

import json
import logging
import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.library import schema
from core.library import uninstall as uninstall_module
from core.library.uninstall import (
    UninstallError,
    apply_uninstall,
    plan_uninstall,
)
from core.library.writer import GenerationWriter


def _publish(root, game: str, gen_id: str, content: bytes = b"data") -> None:
    """提交一份单资产活树索引，供卸载用例搭库。

    Args:
        root: 库根目录。
        game: 游戏 id。
        gen_id: 代际 id。
        content: 一个文件的字节数(用来验释放字节)。

    Returns:
        None
    """
    writer = GenerationWriter(root, game, gen_id)
    file = writer.add_file("bg", "texture", f"{gen_id}.png", content)
    index = writer.write_index(
        schema.SourceRef("v1", "h"),
        [schema.IndexEntry(f"k-{gen_id}", "bg", "grp", [], [file], [], [], True, {})],
    )
    writer.commit(index)
    writer.materialize_derived()


def _add_derived(root, game: str, label: str, content: bytes = b"derived") -> None:
    """在 ``derived/<game>/<label>`` 放一份文档。

    Args:
        root: 库根目录。
        game: 游戏 id。
        label: 相对标签(``"g0001"`` 或 ``"view/g0001"``)。
        content: 写入 ``catalog.json`` 的字节。

    Returns:
        None
    """
    path = root / "derived" / game / label
    path.mkdir(parents=True, exist_ok=True)
    (path / "catalog.json").write_bytes(content)


def _manifest_games(root) -> list[str]:
    """清单里登记的游戏 id(按文件里的顺序)。

    Args:
        root: 库根目录。

    Returns:
        list[str]: 游戏 id 列表;清单缺失时为空。
    """
    path = root / "manifest.json"
    if not path.is_file():
        return []
    return [item["id"] for item in json.loads(path.read_text(encoding="utf-8"))["games"]]


def test_plan_lists_generation_and_derived(tmp_path):
    """计划同时列出代际与派生目录,并记下激活代际与可回收字节。"""
    _publish(tmp_path, "tskx", "g0001", b"x" * 100)
    _add_derived(tmp_path, "tskx", "g0001", b"y" * 40)
    _add_derived(tmp_path, "tskx", "view/g0001", b"z" * 60)

    plan = plan_uninstall(tmp_path, "tskx")
    assert plan.game == "tskx"
    assert plan.generation == "g0001"
    assert plan.directories == ["tskx", "derived/tskx"]
    # 游戏树里还含索引文件,派生目录含 100 字节,所以只断言至少计入两份内容。
    assert plan.freed_bytes >= 200
    # dry-run:盘上什么都没动。
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()


def test_plan_skips_missing_directories(tmp_path):
    """派生目录不存在时只列代际,不凭空造一条待删项。"""
    _publish(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")
    assert plan.directories == ["tskx"]


def test_apply_removes_data_and_pointer(tmp_path):
    """执行后代际与派生目录都消失,清单里不再有该游戏。"""
    _publish(tmp_path, "tskx", "g0001")
    _add_derived(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")

    removed = apply_uninstall(tmp_path, plan)
    assert removed == ["tskx", "derived/tskx"]
    assert not (tmp_path / "tskx").exists()
    assert not (tmp_path / "derived" / "tskx").exists()
    assert _manifest_games(tmp_path) == []


def test_other_games_survive(tmp_path):
    """只摘目标游戏的条目与目录,另一款游戏的代际、派生目录、清单条目原样保留。"""
    _publish(tmp_path, "tskx", "g0001", b"a" * 10)
    _publish(tmp_path, "aoharu", "g0001", b"b" * 20)
    _add_derived(tmp_path, "aoharu", "g0001", b"c" * 30)

    apply_uninstall(tmp_path, plan_uninstall(tmp_path, "tskx"))
    assert _manifest_games(tmp_path) == ["aoharu"]
    assert (tmp_path / "aoharu" / "index" / "g0001.json").is_file()
    assert (tmp_path / "derived" / "aoharu" / "g0001" / "catalog.json").is_file()


def test_pointer_is_removed_before_directories(tmp_path):
    """删目录的那一刻,清单里已经没有该游戏(不留"指针指向已删代际"的窗口)。"""
    _publish(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")
    observed: list[list[str]] = []
    real_rmtree = uninstall_module.shutil.rmtree

    def fake_rmtree(path, *args, **kwargs):
        """记录删除发生时清单的样子,再真的删。"""
        observed.append(_manifest_games(tmp_path))
        return real_rmtree(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(uninstall_module, "shutil", SimpleNamespace(rmtree=fake_rmtree))
        apply_uninstall(tmp_path, plan)
    assert observed == [[]]


def test_partial_failure_reports_only_removed(tmp_path):
    """派生目录删不掉时只报实际删掉的代际,派生目录留在盘上。"""
    _publish(tmp_path, "tskx", "g0001")
    _add_derived(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")
    real_rmtree = uninstall_module.shutil.rmtree

    def flaky_rmtree(path, *args, **kwargs):
        """派生目录一律失败(模拟文件被占用)。"""
        if str(path).endswith("derived" + "\\" + "tskx") or str(path).endswith("derived/tskx"):
            raise OSError("被占用")
        return real_rmtree(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(uninstall_module, "shutil", SimpleNamespace(rmtree=flaky_rmtree))
        removed = apply_uninstall(tmp_path, plan)
    assert removed == ["tskx"]
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()
    # 指针照样摘掉:残留目录由 prune 当孤儿处理,库不会指着一个不存在的代际。
    assert _manifest_games(tmp_path) == []


def test_entry_without_directories_still_removed(tmp_path):
    """清单有条目但目录已被人手工删掉:照常摘指针,返回空列表。"""
    _publish(tmp_path, "tskx", "g0001")
    shutil.rmtree(tmp_path / "tskx")

    plan = plan_uninstall(tmp_path, "tskx")
    assert plan.directories == []
    assert apply_uninstall(tmp_path, plan) == []
    assert _manifest_games(tmp_path) == []


def test_unknown_game_is_rejected(tmp_path):
    """清单里没有该游戏:拒绝,且不改清单、不删目录。"""
    _publish(tmp_path, "tskx", "g0001")

    with pytest.raises(UninstallError, match="未安装"):
        plan_uninstall(tmp_path, "aoharu")
    assert _manifest_games(tmp_path) == ["tskx"]
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()


def test_missing_manifest_is_rejected(tmp_path):
    """库没有清单(空库):拒绝,不能凭目录名猜着删。"""
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)

    with pytest.raises(UninstallError, match="manifest"):
        plan_uninstall(tmp_path, "tskx")
    assert (tmp_path / "generations" / "tskx" / "g0001").is_dir()


@pytest.mark.parametrize("game", ["", "..", "../etc", "a/b", "a\\b", "a.b", "ts kx", None, 7])
def test_illegal_game_id_is_rejected(tmp_path, game):
    """带分隔符、点、空格或非字符串的 id 一律拒绝 —— 卸载不能变成任意目录删除。"""
    _publish(tmp_path, "tskx", "g0001")
    sentinel = tmp_path / "derived" / "keep-me"
    sentinel.mkdir(parents=True)
    (sentinel / "catalog.json").write_text("{}", encoding="utf-8")

    with pytest.raises(UninstallError, match="不合法"):
        plan_uninstall(tmp_path, game)
    assert (sentinel / "catalog.json").is_file()
    assert _manifest_games(tmp_path) == ["tskx"]


def test_uninstall_removes_active_game_tree_and_manifest_pointer(tmp_path):
    """活树布局卸载游戏目录，并从清单中摘除该游戏。"""
    writer = GenerationWriter(tmp_path, "tskx", "g0001")
    file = writer.add_file("bg", "texture", "scene.png", b"scene")
    index = writer.write_index(
        schema.SourceRef("v1", "hash"),
        [schema.IndexEntry("scene", "bg", "group", [], [file], [], [], True, {})],
    )
    writer.commit(index)
    writer.materialize_derived()

    plan = plan_uninstall(tmp_path, "tskx")

    assert "tskx" in plan.directories
    removed = apply_uninstall(tmp_path, plan)

    assert removed == ["tskx"]
    assert not (tmp_path / "tskx").exists()
    assert _manifest_games(tmp_path) == []


def test_apply_rejects_modified_directory_paths_before_removing_pointer(tmp_path):
    """篡改计划加入越界目录时，卸载先拒绝且保留清单指针。"""
    _publish(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")
    poisoned = replace(plan, directories=["../outside"])

    with pytest.raises(UninstallError, match="路径不在卸载白名单"):
        apply_uninstall(tmp_path, poisoned)

    assert _manifest_games(tmp_path) == ["tskx"]
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()


# --- 删除失败:记 warning,返回语义不变 ------------------------------------------


def test_apply_uninstall_logs_failed_removals(tmp_path, caplog, monkeypatch):
    """两个目录都删不掉:返回空列表,每个目录各记一条含相对路径与异常的 warning。"""
    _publish(tmp_path, "tskx", "g0001")
    _add_derived(tmp_path, "tskx", "g0001")
    plan = plan_uninstall(tmp_path, "tskx")
    assert plan.directories == ["tskx", "derived/tskx"]

    def locked_rmtree(path, *args, **kwargs):
        """模拟目录被占用:任何删除都失败。"""
        raise OSError("locked")

    monkeypatch.setattr(uninstall_module.shutil, "rmtree", locked_rmtree)
    with caplog.at_level(logging.WARNING, logger="dsv.uninstall"):
        removed = apply_uninstall(tmp_path, plan)

    assert removed == []
    records = [record for record in caplog.records if record.name == "dsv.uninstall"]
    assert len(records) == 2
    messages = "\n".join(record.getMessage() for record in records)
    assert "tskx (locked)" in messages
    assert "derived/tskx (locked)" in messages
    # 行为不变:目录留在盘上,清单指针照样先摘掉。
    assert (tmp_path / "tskx" / "index" / "g0001.json").is_file()
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()
    assert _manifest_games(tmp_path) == []
