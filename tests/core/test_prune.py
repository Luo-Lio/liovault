"""旧代际清理用例(派生目录纳入清理)。

覆盖:保留个数与激活代际保护、dry-run 不动目录、apply 删除、keep=0、
无清单 fail-safe、激活代际混入计划即拒绝;派生目录随代际一起清理、孤儿派生
目录清理、激活代际的派生目录保护、非代际派生文件不受影响、释放字节计入派生;
删除失败跳过并记 warning、返回语义不变。
"""

import hashlib
import json
import logging
import os
from pathlib import Path

import pytest

from core.library import manifest, schema
from core.library import prune as prune_module
from core.library.paths import asset_relpath
from core.library.prune import DEFAULT_KEEP, apply_prune, plan_prune


def _write_legacy_generation(
    root, game: str, gen_id: str, content: bytes, file_name: str, *, source_file=None
):
    """按旧式 generations 布局写入索引与资产，并激活该代际。

    Args:
        root: 资源库根目录。
        game: 游戏 ID。
        gen_id: 代际 ID。
        content: 资产字节。
        file_name: 代际内资产文件名。
        source_file: 可选的硬链接源文件，用于构造旧库共享 inode。

    Returns:
        schema.GenerationIndex: 写入磁盘并激活的旧式索引。
    """
    root = Path(root)
    digest = hashlib.sha256(content).hexdigest()
    relative = asset_relpath("bg", digest, file_name)
    generation_root = root / "generations" / game / gen_id
    target = generation_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if source_file is None:
        target.write_bytes(content)
    else:
        os.link(source_file, target)

    file = schema.LibraryFile(relative, "texture", len(content), digest)
    entry = schema.IndexEntry(
        f"k-{gen_id}", "bg", "grp", [], [file], [], [], True, {}
    )
    index = schema.GenerationIndex(
        schema.SCHEMA,
        game,
        gen_id,
        schema.SourceRef("v1", "h"),
        [entry],
    )
    index_path = generation_root / "index.json"
    index_path.write_text(json.dumps(index.to_dict()), encoding="utf-8")
    manifest.activate(root, game, gen_id, index)
    return index


def _publish_generation(root, game: str, gen_id: str, content: bytes) -> None:
    """写一份旧式 generations 代际，供旧布局清理兼容用例搭库。"""
    _write_legacy_generation(root, game, gen_id, content, f"{gen_id}.png")


def _generations(root, game: str) -> list[str]:
    base = root / "generations" / game
    return sorted(p.name for p in base.iterdir()) if base.is_dir() else []


def test_plan_keeps_active_plus_recent_and_dry_run_touches_nothing(tmp_path):
    """keep=3:激活 g0005,其余 g0001..g0004 里只留最近 3 个,最旧的 g0001 待删;不删盘。"""
    for i in range(1, 6):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
    plan = plan_prune(tmp_path, "tskx", keep=DEFAULT_KEEP)
    assert plan.active == "g0005"
    assert plan.remove == ["g0001"]
    assert plan.kept == ["g0002", "g0003", "g0004", "g0005"]
    assert plan.freed_bytes > 0
    assert _generations(tmp_path, "tskx") == ["g0001", "g0002", "g0003", "g0004", "g0005"]


def test_apply_prune_removes_only_planned(tmp_path):
    """apply 只删计划内代际,激活代际与保留代际原样。"""
    for i in range(1, 5):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
    plan = plan_prune(tmp_path, "tskx", keep=2)
    assert plan.remove == ["g0001"]
    assert apply_prune(tmp_path, plan) == ["g0001"]
    assert _generations(tmp_path, "tskx") == ["g0002", "g0003", "g0004"]


def test_keep_zero_keeps_only_active(tmp_path):
    """keep=0:只留激活代际。"""
    for i in range(1, 4):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001", "g0002"]
    assert apply_prune(tmp_path, plan) == ["g0001", "g0002"]
    assert _generations(tmp_path, "tskx") == ["g0003"]


def test_missing_manifest_is_fail_safe(tmp_path):
    """激活代际读不出(无清单):什么都不删。"""
    base = tmp_path / "generations" / "tskx"
    for gen in ("g0001", "g0002", "g0003", "g0004", "g0005"):
        (base / gen).mkdir(parents=True)
        (base / gen / "f.bin").write_bytes(b"x")
    plan = plan_prune(tmp_path, "tskx", keep=DEFAULT_KEEP)
    assert plan.remove == [] and plan.active is None
    assert apply_prune(tmp_path, plan) == []
    assert len(_generations(tmp_path, "tskx")) == 5


def test_active_generation_never_in_plan(tmp_path):
    """激活代际混进计划(防御性):apply 直接拒绝。"""
    for i in range(1, 3):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.active == "g0002" and plan.remove == ["g0001"]
    poisoned = type(plan)(plan.game, plan.active, plan.keep, plan.kept, ["g0002"], 0)
    with pytest.raises(RuntimeError):
        apply_prune(tmp_path, poisoned)
    assert _generations(tmp_path, "tskx") == ["g0001", "g0002"]


# --- 释放字节数按 inode 链接会计 ---------------------------------------
# 发布流的合并 + 硬链接让旧代际的文件同时挂在激活代际上;
# 删这样的旧代际实际释放应为 0,计划必须如实呈现。


def _publish_same_file(root, gen_id: str, content: bytes) -> None:
    """写同名同内容旧式代际，后续版本用硬链接复现旧库共享 inode。"""
    current = manifest.read_manifest(root)
    source_file = None
    if current is not None:
        active = next(item for item in current.games if item.id == "tskx")
        digest = hashlib.sha256(content).hexdigest()
        relative = asset_relpath("bg", digest, "x.png")
        source_file = root / "generations" / "tskx" / active.generation / relative
    _write_legacy_generation(
        root, "tskx", gen_id, content, "x.png", source_file=source_file
    )


def test_prune_freed_bytes_zero_when_old_shares_inodes_with_kept(tmp_path):
    """合并流的旧代际与激活代际共享 inode:计划只释放独占部分(index)。"""
    content = b"hardlinked-bytes" * 64
    for i in range(1, 4):
        _publish_same_file(tmp_path, f"g{i:04d}", content)
    # 三代各含同一份文件(合并语义),同一 inode 挂三处。
    plan = plan_prune(tmp_path, "tskx", keep=1)
    assert plan.remove == ["g0001"]
    naive = sum(
        f.stat().st_size
        for f in (tmp_path / "generations" / "tskx" / "g0001").rglob("*")
        if f.is_file()
    )
    assert naive > 0
    # 共享的 x.png(1088B)放不出来;独占的 index.json(每代各一份)按实释放。
    index_size = (tmp_path / "generations" / "tskx" / "g0001" / "index.json").stat().st_size
    assert plan.freed_bytes == index_size
    assert index_size < naive  # 证明大头(x.png)确实因共享而未计
    assert apply_prune(tmp_path, plan) == ["g0001"]
    kept_file = next((tmp_path / "generations" / "tskx" / "g0002").rglob("*.png"))
    assert kept_file.read_bytes() == content


def test_prune_freed_bytes_counts_unshared_files(tmp_path):
    """没有硬链接共享时,释放字节等于朴素合计(手工目录,不走合并)。"""
    import json

    base = tmp_path / "generations" / "tskx"
    for gen in ("g0001", "g0002"):
        (base / gen).mkdir(parents=True)
        (base / gen / "a.bin").write_bytes(b"x" * 128)
        (base / gen / "b.bin").write_bytes(b"y" * 64)
    # g0002 与 g0001 同名文件内容不同(不是硬链接),把清单指向 g0002。
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "schema": 1, "tool_version": "t", "generated_at": "2026-01-01T00:00:00Z",
            "games": [{
                "id": "tskx", "generation": "g0002", "path": "generations/tskx/g0002",
                "source_asset_version": "v", "entry_count": 2, "complete": True,
            }],
        }),
        encoding="utf-8",
    )
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001"]
    assert plan.freed_bytes == 128 + 64  # 无共享 → 朴素合计


def test_prune_freed_bytes_partial_share(tmp_path):
    """一半共享一半独占:只计独占部分(链接会计的混合场景)。"""
    import json

    base = tmp_path / "generations" / "tskx"
    (base / "g0001").mkdir(parents=True)
    (base / "g0002").mkdir(parents=True)
    # 共享文件:g0001 与 g0002 硬链接同一 inode。
    shared = base / "g0001" / "shared.bin"
    shared.write_bytes(b"s" * 100)
    os.link(shared, base / "g0002" / "shared.bin")
    # 独占文件:只在 g0001。
    (base / "g0001" / "only.bin").write_bytes(b"o" * 40)
    (tmp_path / "manifest.json").write_text(
        json.dumps({
            "schema": 1, "tool_version": "t", "generated_at": "2026-01-01T00:00:00Z",
            "games": [{
                "id": "tskx", "generation": "g0002", "path": "generations/tskx/g0002",
                "source_asset_version": "v", "entry_count": 2, "complete": True,
            }],
        }),
        encoding="utf-8",
    )
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001"]
    assert plan.freed_bytes == 40  # shared 链接还在 g0002,只释放独占的 40B


# --- 派生目录随代际一起清理 -----------------------------------------


def _add_derived(root, game: str, label: str, content: bytes = b"derived") -> None:
    """造一个派生目录(``<gen>`` 或 ``view/<gen>``),内含一份文档。

    Args:
        root: 库根目录。
        game: 游戏 id。
        label: ``derived/<game>`` 下的相对标签,如 ``"g0001"`` 或 ``"view/g0001"``。
        content: 写入 ``catalog.json`` 的字节,用来验证释放字节。

    Returns:
        None
    """
    path = root / "derived" / game / label
    path.mkdir(parents=True, exist_ok=True)
    (path / "catalog.json").write_bytes(content)


def _write_manifest(root, game: str, generation: str) -> None:
    """写一份只指向某个代际的最小清单(不走发布流,便于手工搭目录)。

    Args:
        root: 库根目录。
        game: 游戏 id。
        generation: 激活代际 id。

    Returns:
        None
    """
    import json

    (root / "manifest.json").write_text(
        json.dumps({
            "schema": 1, "tool_version": "t", "generated_at": "2026-01-01T00:00:00Z",
            "games": [{
                "id": game, "generation": generation, "path": f"generations/{game}/{generation}",
                "source_asset_version": "v", "entry_count": 1, "complete": True,
            }],
        }),
        encoding="utf-8",
    )


def test_derived_follows_removed_generation(tmp_path):
    """待删代际的 ``<gen>`` 与 ``view/<gen>`` 都进计划,保留代的派生目录不动。"""
    for i in range(1, 4):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
        _add_derived(tmp_path, "tskx", f"g{i:04d}")
        _add_derived(tmp_path, "tskx", f"view/g{i:04d}")

    # 3 代 + keep=1:激活 g0003,保留 1 个旧代(g0002),只有 g0001 进计划。
    plan = plan_prune(tmp_path, "tskx", keep=1)
    assert plan.remove == ["g0001"]
    assert plan.remove_derived == ["g0001", "view/g0001"]
    # dry-run:一个目录都不动。
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()

    assert apply_prune(tmp_path, plan) == ["g0001"]
    for label in ("g0001", "view/g0001"):
        assert not (tmp_path / "derived" / "tskx" / label).exists()
    for label in ("g0002", "view/g0002", "g0003", "view/g0003"):
        assert (tmp_path / "derived" / "tskx" / label / "catalog.json").is_file()


def test_orphan_derived_is_cleaned(tmp_path):
    """代际本体已不存在的派生目录(孤儿)一并清理。"""
    _publish_generation(tmp_path, "tskx", "g0001", b"one")
    _add_derived(tmp_path, "tskx", "g0009")
    _add_derived(tmp_path, "tskx", "view/g0009")

    plan = plan_prune(tmp_path, "tskx", keep=DEFAULT_KEEP)
    assert plan.remove == []
    assert plan.remove_derived == ["g0009", "view/g0009"]
    apply_prune(tmp_path, plan)
    assert not (tmp_path / "derived" / "tskx" / "g0009").exists()
    assert not (tmp_path / "derived" / "tskx" / "view" / "g0009").exists()


def test_active_generation_derived_is_protected_when_generation_missing(tmp_path):
    """激活代的派生目录永不列入:即使代际本体已被手工删掉。"""
    _write_manifest(tmp_path, "tskx", "g0002")
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)
    _add_derived(tmp_path, "tskx", "g0002")
    _add_derived(tmp_path, "tskx", "view/g0002")

    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.active == "g0002"
    assert plan.remove_derived == []
    apply_prune(tmp_path, plan)
    assert (tmp_path / "derived" / "tskx" / "g0002" / "catalog.json").is_file()
    assert (tmp_path / "derived" / "tskx" / "view" / "g0002").is_dir()


def test_non_generation_derived_files_are_left_alone(tmp_path):
    """``derived/<game>`` 下的非代际文件(book.json 等)不进计划,也不被删。"""
    _publish_generation(tmp_path, "tskx", "g0001", b"one")
    base = tmp_path / "derived" / "tskx"
    base.mkdir(parents=True)
    (base / "book.json").write_text("{}", encoding="utf-8")
    (base / "summary.md").write_text("# 摘要", encoding="utf-8")
    _add_derived(tmp_path, "tskx", "g0009")

    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove_derived == ["g0009"]
    apply_prune(tmp_path, plan)
    assert (base / "book.json").is_file()
    assert (base / "summary.md").is_file()
    assert not (base / "g0009").exists()


def test_freed_bytes_includes_derived(tmp_path):
    """释放字节把待删的派生目录算进去(代际目录为空时就是派生目录之和)。"""
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)
    (tmp_path / "generations" / "tskx" / "g0002").mkdir(parents=True)
    _write_manifest(tmp_path, "tskx", "g0002")
    _add_derived(tmp_path, "tskx", "g0001", b"a" * 40)
    _add_derived(tmp_path, "tskx", "view/g0001", b"b" * 60)

    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001"]
    assert plan.freed_bytes == 100


def test_missing_manifest_leaves_derived_untouched(tmp_path):
    """激活代际读不出(无清单):代际与派生目录都不删(fail-safe)。"""
    (tmp_path / "generations" / "tskx" / "g0001").mkdir(parents=True)
    _add_derived(tmp_path, "tskx", "g0001")

    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.active is None
    assert plan.remove == [] and plan.remove_derived == []
    assert apply_prune(tmp_path, plan) == []
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()


# --- 删除失败:记 warning 并跳过,返回语义不变 -----------------------------------


def test_apply_prune_logs_failed_removals_and_skips_them(tmp_path, caplog, monkeypatch):
    """rmtree 全部失败:返回空列表,派生目录与代际各记一条含路径的 warning。"""
    for i in range(1, 3):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
        _add_derived(tmp_path, "tskx", f"g{i:04d}")
        _add_derived(tmp_path, "tskx", f"view/g{i:04d}")
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001"]
    assert plan.remove_derived == ["g0001", "view/g0001"]

    def locked_rmtree(path, *args, **kwargs):
        """模拟目录被占用:任何删除都失败。"""
        raise OSError("locked")

    monkeypatch.setattr(prune_module.shutil, "rmtree", locked_rmtree)
    with caplog.at_level(logging.WARNING, logger="dsv.prune"):
        removed = apply_prune(tmp_path, plan)

    assert removed == []
    records = [record for record in caplog.records if record.name == "dsv.prune"]
    assert len(records) == 3  # 两个派生目录(g0001、view/g0001)+ 一个代际目录
    messages = "\n".join(record.getMessage() for record in records)
    assert f"{tmp_path / 'derived' / 'tskx' / 'g0001'} (locked)" in messages
    assert f"{tmp_path / 'derived' / 'tskx' / 'view' / 'g0001'} (locked)" in messages
    assert f"{tmp_path / 'generations' / 'tskx' / 'g0001'} (locked)" in messages
    # 行为不变:删失败的目录留在盘上。
    assert (tmp_path / "derived" / "tskx" / "g0001").is_dir()
    assert (tmp_path / "generations" / "tskx" / "g0001").is_dir()


def test_apply_prune_continues_after_one_generation_fails(tmp_path, caplog, monkeypatch):
    """一个代际删不掉:其余照删,返回值只含真正删掉的代际。"""
    for i in range(1, 4):
        _publish_generation(tmp_path, "tskx", f"g{i:04d}", f"data-{i}".encode())
    plan = plan_prune(tmp_path, "tskx", keep=0)
    assert plan.remove == ["g0001", "g0002"]
    real_rmtree = prune_module.shutil.rmtree

    def flaky_rmtree(path, *args, **kwargs):
        """只让 g0001 的删除失败,模拟旧的占用文件。"""
        if Path(path).name == "g0001":
            raise OSError("locked")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(prune_module.shutil, "rmtree", flaky_rmtree)
    with caplog.at_level(logging.WARNING, logger="dsv.prune"):
        removed = apply_prune(tmp_path, plan)

    assert removed == ["g0002"]
    records = [record for record in caplog.records if record.name == "dsv.prune"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert str(tmp_path / "generations" / "tskx" / "g0001") in message
    assert "locked" in message
    assert (tmp_path / "generations" / "tskx" / "g0001").is_dir()
    assert not (tmp_path / "generations" / "tskx" / "g0002").exists()
