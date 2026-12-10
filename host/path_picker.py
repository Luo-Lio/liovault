"""本机 ZIP/目录路径选择对话框。"""

from __future__ import annotations

import contextlib
import threading


def pick_path(kind: str) -> str:
    """在独立线程中打开系统路径选择框,取消时返回空字符串。

    Args:
        kind: ``zip`` 选择资源包,``plugin`` 选择游戏插件 ZIP,``directory`` 选择目录。

    Returns:
        str: 用户选择的路径;取消时为空字符串。

    Raises:
        ValueError: ``kind`` 不受支持。
        RuntimeError: tkinter 对话框初始化或显示失败。
    """
    if kind not in ("zip", "plugin", "directory"):
        raise ValueError("kind 必须是 zip、plugin 或 directory")

    result: dict[str, str] = {}
    failures: list[BaseException] = []

    def show_dialog() -> None:
        root = None
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            root.update()
            if kind in ("zip", "plugin"):
                title = "选择游戏插件 ZIP 包" if kind == "plugin" else "选择资源包 ZIP 文件"
                label = "游戏插件" if kind == "plugin" else "ZIP 资源包"
                selected = filedialog.askopenfilename(
                    title=title,
                    filetypes=((label, "*.zip"), ("所有文件", "*.*")),
                )
            else:
                selected = filedialog.askdirectory(
                    title="选择资源包目录",
                    mustexist=True,
                )
            result["path"] = selected if isinstance(selected, str) else ""
        except BaseException as exc:
            failures.append(exc)
        finally:
            if root is not None:
                with contextlib.suppress(Exception):
                    root.destroy()

    thread = threading.Thread(target=show_dialog, name="dsv-path-picker", daemon=True)
    thread.start()
    thread.join()
    if failures:
        raise RuntimeError(f"无法打开本机路径选择器: {failures[0]}") from failures[0]
    return result.get("path", "")
