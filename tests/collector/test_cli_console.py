"""无控制台冻结程序的父终端附加逻辑。"""

import sys
import types

from collector import cli


def test_attach_parent_console_keeps_existing_output(monkeypatch):
    """已有标准输出(源码运行或 pytest)时不做任何改动。"""
    monkeypatch.setattr(cli.os, "name", "nt")
    stream = object()
    monkeypatch.setattr(sys, "stdout", stream)

    assert cli._attach_parent_console() is False
    assert sys.stdout is stream


def test_attach_parent_console_skips_non_windows(monkeypatch):
    """非 Windows 平台没有控制台附加语义。"""
    monkeypatch.setattr(cli.os, "name", "posix")
    monkeypatch.setattr(sys, "stdout", None)

    assert cli._attach_parent_console() is False
    assert sys.stdout is None


def test_attach_parent_console_without_parent_console(monkeypatch):
    """资源管理器双击时父进程没有控制台,附加失败且不新建窗口。"""
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(sys, "stdout", None)

    class FakeKernel32:
        @staticmethod
        def AttachConsole(_process_id):
            return 0

    fake_ctypes = types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=FakeKernel32())
    )
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    assert cli._attach_parent_console() is False
    assert sys.stdout is None


def test_attach_parent_console_uses_console_codepage(monkeypatch):
    """输出按父控制台代码页编码,GBK 终端里的中文不乱码。"""
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(sys, "stdout", None)

    class FakeKernel32:
        @staticmethod
        def AttachConsole(_process_id):
            return 1

        @staticmethod
        def GetConsoleOutputCP():
            return 936

    fake_ctypes = types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=FakeKernel32())
    )
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    stream = object()
    opened = {}

    def fake_open(*_args, **kwargs):
        opened.update(kwargs)
        return stream

    monkeypatch.setattr("builtins.open", fake_open)

    assert cli._attach_parent_console() is True
    assert opened["encoding"] == "cp936"
    assert sys.stdout is stream
    assert sys.stderr is stream
