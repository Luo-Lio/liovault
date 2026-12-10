"""库标记 ``library.json``。

库根第一次被任何工具打开时补写 ``library.json``:记录 ``schema`` 与
``library_id``。ID 一经生成**永不改写** —— 库目录整体搬家后,把配置里的路径
改成新位置,按 ``library_id`` 立即认出是同一座库(不做迁移命令)。

规则:

- 缺失 → 补写(原子:同目录 ``*.tmp`` + ``os.replace``);
- 存在且合法 → 原样返回,不重写;
- 存在但 JSON 损坏或结构不对 → :class:`LibraryMarkError`;
- ``schema`` 不是 :data:`~core.library.schema.SCHEMA` →
  :class:`~core.library.schema.IncompatibleLibrary`。
**绝不静默覆盖** —— 看不懂的文件宁失败。
"""

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from core.fsutil import atomic_write_json
from core.library.schema import SCHEMA, IncompatibleLibrary

#: 库标记文件名(库根下,与 ``manifest.json`` 同级)。
LIBRARY_NAME = "library.json"


class LibraryMarkError(RuntimeError):
    """``library.json`` 存在但读不出合法标记(损坏或 schema 不认识)。"""


@dataclass(frozen=True)
class LibraryMark:
    """库标记:格式版本与库身份。

    Attributes:
        schema: 标记的格式版本(写盘时取 :data:`~core.library.schema.SCHEMA`)。
        library_id: 库身份(uuid4 hex,32 位小写;搬家不变)。
    """

    schema: int
    library_id: str

    def to_dict(self) -> dict:
        """转成落盘 JSON 文档。

        Returns:
            dict: ``{"schema": ..., "library_id": "..."}``。

        复杂度:
            时间/空间 O(1)。
        """
        return {"schema": self.schema, "library_id": self.library_id}


def read_library(library_root: str | os.PathLike[str]) -> LibraryMark | None:
    """读库标记;文件不存在 → ``None``(还不是一座库)。

    Args:
        library_root: 库根目录。

    Returns:
        LibraryMark | None: 合法标记;文件缺失为 ``None``。

    Raises:
        LibraryMarkError: 文件存在但 JSON 损坏或结构不对。
        IncompatibleLibrary: ``schema`` 与当前工具不兼容。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    path = Path(library_root) / LIBRARY_NAME
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LibraryMarkError(f"{path} 无法解析({exc});请人工检查,不自动覆盖。") from exc
    if not isinstance(raw, dict):
        raise LibraryMarkError(f"{path} 不是 JSON 对象;请人工检查,不自动覆盖。")
    schema_value = raw.get("schema")
    library_id = raw.get("library_id")
    if not isinstance(library_id, str) or not library_id:
        raise LibraryMarkError(
            f"{path} 的 library_id={library_id!r} 不合法;请人工检查,不自动覆盖。"
        )
    if schema_value != SCHEMA:
        raise IncompatibleLibrary(
            f"{path} 的 schema={schema_value!r} 与当前工具(SCHEMA={SCHEMA})不兼容。"
        )
    return LibraryMark(int(schema_value), library_id)


def ensure_library(library_root: str | os.PathLike[str]) -> LibraryMark:
    """读库标记,缺失时补写(旧库首次打开的兼容路径)。

    Args:
        library_root: 库根目录(不存在则连同目录创建)。

    Returns:
        LibraryMark: 当前库标记(既有或新建)。

    Raises:
        LibraryMarkError: 既有标记损坏(见 :func:`read_library`)。
        IncompatibleLibrary: 既有标记的 ``schema`` 不兼容。
        OSError: 创建目录或写入失败。

    复杂度:
        时间 O(文件大小),空间同阶。
    """
    existing = read_library(library_root)
    if existing is not None:
        return existing
    root = Path(library_root)
    root.mkdir(parents=True, exist_ok=True)
    mark = LibraryMark(SCHEMA, uuid.uuid4().hex)
    target = root / LIBRARY_NAME
    atomic_write_json(target, mark.to_dict())
    return mark
