import multiprocessing
import threading

import pytest

from core.library.locks import CollectionInProgressError, game_collection_lock


def _hold_lock(root, ready, release):
    """子进程持有采集锁直到测试释放屏障。"""
    with game_collection_lock(root, "tskx"):
        ready.set()
        release.wait(10)


def test_same_process_duplicate_collection_is_rejected(tmp_path):
    """同进程的第二个任务不等待，不会进入目录发布阶段。"""
    entered = threading.Event()
    release = threading.Event()

    def hold():
        with game_collection_lock(tmp_path, "tskx"):
            entered.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    assert entered.wait(5)
    try:
        with (
            pytest.raises(CollectionInProgressError, match="已有任务在跑"),
            game_collection_lock(tmp_path, "tskx"),
        ):
            pass
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()


def test_cross_process_duplicate_collection_is_rejected(tmp_path):
    """另一进程持锁时，本进程收到相同的人话错误。"""
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_hold_lock, args=(str(tmp_path), ready, release))
    process.start()
    try:
        assert ready.wait(10)
        with (
            pytest.raises(CollectionInProgressError, match="已有任务在跑"),
            game_collection_lock(tmp_path, "tskx"),
        ):
            pass
    finally:
        release.set()
        process.join(10)
    assert process.exitcode == 0


@pytest.mark.parametrize("game", ["", "../tskx", "tskx/view", "C:tskx"])
def test_collection_lock_rejects_unsafe_game_ids(tmp_path, game):
    """锁名只接受单个安全游戏 ID，避免路径穿越和盘符注入。"""
    with pytest.raises(ValueError), game_collection_lock(tmp_path, game):
        pass
