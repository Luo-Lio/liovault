"""原生插件文件选择框配置。"""

from __future__ import annotations

import sys
import types

from host.path_picker import pick_path


def test_plugin_picker_uses_plugin_zip_title_and_filter(monkeypatch):
    calls = []

    class FakeRoot:
        def withdraw(self):
            return None

        def attributes(self, name, value):
            return None

        def update(self):
            return None

        def destroy(self):
            return None

    def askopenfilename(**kwargs):
        calls.append(kwargs)
        return "C:/selected/game-plugin.zip"

    tkinter = types.ModuleType("tkinter")
    tkinter.Tk = FakeRoot
    filedialog = types.ModuleType("tkinter.filedialog")
    filedialog.askopenfilename = askopenfilename
    tkinter.filedialog = filedialog
    monkeypatch.setitem(sys.modules, "tkinter", tkinter)
    monkeypatch.setitem(sys.modules, "tkinter.filedialog", filedialog)

    assert pick_path("plugin") == "C:/selected/game-plugin.zip"
    assert calls[0]["title"] == "选择游戏插件 ZIP 包"
    assert "*.zip" in str(calls[0]["filetypes"])
