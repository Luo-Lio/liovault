"""轮转日志模块的格式、目录与读取边界。"""

import logging
import re

import pytest

from host import logs


@pytest.fixture
def isolated_logs(tmp_path, monkeypatch):
    """把日志路径指向 pytest 临时目录，并清理全局 logger 状态。"""
    directory = tmp_path / "isolated-logs"
    monkeypatch.setenv("DSV_LOG_DIR", str(directory))
    logs.reset_for_tests()
    yield directory
    logs.reset_for_tests()


def test_log_dir_uses_dsv_log_dir_override(isolated_logs):
    """环境变量覆盖默认用户数据目录，日志文件使用固定文件名。"""
    assert logs.log_dir() == isolated_logs
    assert logs.log_path() == isolated_logs / "liovault.log"


def test_setup_logging_is_idempotent_and_writes_utc_lines(isolated_logs):
    """重复装配不增加 handler，文件与内存读取使用 UTC ISO 时间。"""
    logger = logs.setup_logging(level=logging.INFO)
    count = len(logger.handlers)

    assert count >= 1
    assert logs.setup_logging(level=logging.INFO) is logger
    assert len(logger.handlers) == count

    logs.get_logger("host").info("服务启动")
    line = logs.tail(1)[0]
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ INFO dsv\.host 服务启动$", line)
    assert logs.recent(1) == [line]


def test_tail_handles_empty_missing_zero_and_limits(isolated_logs, tmp_path):
    """缺失与空文件返回空列表，limit 控制结果行数。"""
    empty = tmp_path / "empty.log"
    assert logs.tail(path=empty) == []
    empty.write_text("", encoding="utf-8")
    assert logs.tail(path=empty) == []

    empty.write_text("one\ntwo\nthree\n", encoding="utf-8")
    assert logs.tail(0, path=empty) == []
    assert logs.tail(1, path=empty) == ["three"]
    assert logs.tail(20, path=empty) == ["one", "two", "three"]


def test_tail_reads_at_most_the_last_256_kib(isolated_logs, tmp_path):
    """超出读取窗口的旧行被截掉，末尾完整行仍可读。"""
    file = tmp_path / "large.log"
    old_line = "old" * 1000
    file.write_text(old_line + "\nlast\n", encoding="utf-8")

    assert logs.tail(10, path=file) == [old_line, "last"]

    file.write_text("x" * (256 * 1024 + 10) + "\nrecent\n", encoding="utf-8")
    assert logs.tail(10, path=file) == ["recent"]


def test_rotation_keeps_tail_available_and_recent_lines(isolated_logs):
    """超过 2 MiB 后产生轮转文件，当前文件和内存缓冲仍能读取新行。"""
    logger = logs.setup_logging()
    message = "x" * 120_000
    for index in range(40):
        logs.get_logger("task").info("记录-%02d %s", index, message)

    assert logs.log_path().is_file()
    assert logs.log_path().with_name("liovault.log.1").is_file()
    assert "记录-39" in logs.tail(1)[0]
    assert "记录-39" in logs.recent(1)[0]
    rotating = next(handler for handler in logger.handlers if isinstance(handler, logging.handlers.RotatingFileHandler))
    assert rotating.maxBytes == 2 * 1024 * 1024
    assert rotating.backupCount == 3


def test_tail_all_reads_rotated_backups_in_time_order(tmp_path):
    """轮转备份按 .3、.2、.1、主文件顺序拼接,重启后也能看到上一轮日志。"""
    main = tmp_path / "liovault.log"
    (tmp_path / "liovault.log.1").write_text("上一轮第二行\n上一轮第三行\n", encoding="utf-8")
    (tmp_path / "liovault.log.2").write_text("上一轮第一行\n", encoding="utf-8")
    main.write_text("本次启动\n", encoding="utf-8")

    assert logs.tail_all(10, path=main) == [
        "上一轮第一行",
        "上一轮第二行",
        "上一轮第三行",
        "本次启动",
    ]
    assert logs.tail_all(2, path=main) == ["上一轮第三行", "本次启动"]
    assert logs.tail_all(0, path=main) == []
    assert logs.tail_all(5, path=tmp_path / "missing.log") == []


def test_reset_for_tests_removes_owned_handlers_and_recent_lines(isolated_logs):
    """测试重置会关闭已装配 handler，并清空内存缓冲。"""
    logger = logs.setup_logging()
    logs.get_logger("host").info("临时内容")
    assert logs.recent(1)

    logs.reset_for_tests()

    assert not logger.handlers
    assert logs.recent(10) == []
