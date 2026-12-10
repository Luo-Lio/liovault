"""同目录原子文件写入工具。"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Any

from core.jsonutil import json_bytes


def _atomic_write(
    path: str | os.PathLike[str],
    data: str | bytes,
    *,
    encoding: str | None,
    newline: str | None,
    fsync: bool,
    mode: int | None,
) -> None:
    target = Path(path)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    temporary = Path(temporary_name)
    open_descriptor: int | None = descriptor
    stream: Any
    try:
        if isinstance(data, bytes):
            stream = os.fdopen(descriptor, "wb")
        else:
            stream = os.fdopen(
                descriptor,
                "w",
                encoding=encoding,
                newline=newline,
            )
        open_descriptor = None
        with stream:
            stream.write(data)
            stream.flush()
            if fsync:
                os.fsync(stream.fileno())
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        if open_descriptor is not None:
            with contextlib.suppress(OSError):
                os.close(open_descriptor)
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    fsync: bool = True,
    mode: int | None = None,
) -> None:
    """以同目录唯一临时文件原子写入字节。

    父目录必须已存在。指定 ``mode`` 时会在替换前尝试设置临时文件权限；
    ``os.chmod`` 的 ``OSError`` 会忽略，以兼容凭证文件原有的权限处理行为。
    """
    _atomic_write(
        path,
        data,
        encoding=None,
        newline=None,
        fsync=fsync,
        mode=mode,
    )


def atomic_write_text(
    path: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = "\n",
    fsync: bool = True,
    mode: int | None = None,
) -> None:
    """以同目录唯一临时文件原子写入文本。

    父目录必须已存在。指定 ``mode`` 时会在替换前尝试设置临时文件权限；
    ``os.chmod`` 的 ``OSError`` 会忽略，以兼容凭证文件原有的权限处理行为。
    """
    _atomic_write(
        path,
        text,
        encoding=encoding,
        newline=newline,
        fsync=fsync,
        mode=mode,
    )


def atomic_write_json(
    path: str | os.PathLike[str],
    doc: Any,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
    trailing_newline: bool = True,
    fsync: bool = True,
    mode: int | None = None,
) -> None:
    """序列化 JSON 后原子写入；默认 UTF-8、缩进两格并以一个换行结尾。

    父目录必须已存在。指定 ``mode`` 时会在替换前尝试设置临时文件权限；
    ``os.chmod`` 的 ``OSError`` 会忽略，以兼容凭证文件原有的权限处理行为。
    """
    text = json_bytes(
        doc,
        ensure_ascii=ensure_ascii,
        indent=indent,
        newline=trailing_newline,
    ).decode("utf-8")
    atomic_write_text(
        path,
        text,
        encoding="utf-8",
        newline="\n",
        fsync=fsync,
        mode=mode,
    )
