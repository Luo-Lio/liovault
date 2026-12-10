"""插件目录快照的打包工具：裁剪索引、复制文件、写 ``seed.json``。

各游戏插件在发布前调用本模块生成 ``plugin-src/<id>/seed/``；主程序安装插件
时由 :mod:`core.library.seed` 校验并发布。格式只在这里定义一次，避免两款
游戏各写一套描述文件。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

#: 快照描述版本；必须与 :data:`core.library.seed.SEED_SCHEMA` 一致。
SEED_SCHEMA = 1

#: 索引条目只保留观看层与下载合并需要的字段；文件表另行按实际随包文件裁剪。
_ENTRY_FIELDS = (
    "key",
    "kind",
    "group",
    "tags",
    "source_bundles",
    "depends_on",
    "complete",
    "ext",
    "closure_issues",
)


class SeedPackError(RuntimeError):
    """打包参数或输入文件不合法。"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(document: Any) -> bytes:
    return json.dumps(
        document, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def strip_index(
    document: Mapping[str, Any],
    keep_paths: Iterable[str],
    *,
    keep_files: bool = True,
) -> dict[str, Any]:
    """裁剪一份完整代际索引，只保留元数据与选中的文件。

    Args:
        document: 真实库的 ``index/<generation>.json`` 解析结果。
        keep_paths: 需要随快照发布的代际相对文件路径。
        keep_files: 为 ``False`` 时丢弃全部文件，仅保留条目元数据。

    Returns:
        dict: 可直接写成快照 ``index.json`` 的文档；条目数与原索引一致。

    Raises:
        SeedPackError: 原文档缺少身份字段或条目不是数组。
    """
    if not isinstance(document, Mapping):
        raise SeedPackError("索引必须是 JSON 对象")
    schema = document.get("schema")
    game = document.get("game")
    generation = document.get("generation")
    source = document.get("source")
    entries = document.get("entries")
    if not isinstance(entries, list):
        raise SeedPackError("索引 entries 必须是数组")
    if not isinstance(game, str) or not isinstance(generation, str):
        raise SeedPackError("索引缺少 game/generation")
    if not isinstance(source, Mapping):
        raise SeedPackError("索引缺少 source")

    wanted = {str(path) for path in keep_paths}
    kept: list[dict[str, Any]] = []
    for position, raw in enumerate(entries):
        if not isinstance(raw, Mapping):
            raise SeedPackError(f"entries[{position}] 不是对象")
        item = {name: raw[name] for name in _ENTRY_FIELDS if name in raw}
        item.setdefault("group", "")
        item.setdefault("tags", [])
        item.setdefault("source_bundles", [])
        item.setdefault("depends_on", [])
        item.setdefault("complete", False)
        item.setdefault("ext", {})
        files: list[dict[str, Any]] = []
        if keep_files:
            raw_files = raw.get("files")
            if isinstance(raw_files, list):
                for candidate in raw_files:
                    if not isinstance(candidate, Mapping):
                        continue
                    path = candidate.get("path")
                    if path in wanted:
                        files.append(dict(candidate))
        item["files"] = files
        item["complete"] = bool(item.get("complete")) and bool(files)
        kept.append(item)
    return {
        "schema": schema,
        "game": game,
        "generation": generation,
        "source": dict(source),
        "entries": kept,
    }


class SeedWriter:
    """把一份快照写进目标目录，并在结束时生成带哈希的 ``seed.json``。

    Args:
        root: 输出目录（通常是插件仓的 ``seed/``）；写入前会清空。
        game: 游戏 id。
        generation: 快照代际 id。
        source: 索引的源身份，必须与 ``index.json`` 中的 ``source`` 一致。
    """

    def __init__(
        self,
        root: str | Path,
        *,
        game: str,
        generation: str,
        source: Mapping[str, Any],
    ) -> None:
        self.root = Path(root)
        self.game = game
        self.generation = generation
        self.source = dict(source)
        self._files: dict[str, dict[str, Any]] = {}
        self._entry_count: int | None = None
        self._download: dict[str, Any] | None = None
        self._catalogs: list[dict[str, Any]] = []

    def _reset(self) -> None:
        if self.root.exists():
            if self.root.is_symlink():
                raise SeedPackError(f"输出目录不能是链接: {self.root}")
            shutil.rmtree(self.root)
        self.root.mkdir(parents=True)

    def _target(self, relative: str) -> Path:
        if relative.startswith("/") or "\\" in relative or ".." in relative.split("/"):
            raise SeedPackError(f"不安全的快照路径: {relative!r}")
        if not (
            relative == "index.json" or relative.startswith(("derived/", "assets/", "story/", "native-ui/", "catalog/", "download/"))
        ):
            raise SeedPackError(f"快照路径不在允许的前缀内: {relative!r}")
        target = self.root.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def add_bytes(self, relative: str, data: bytes) -> None:
        """写入一份内存字节并登记哈希。"""
        target = self._target(relative)
        target.write_bytes(data)
        self._files[relative] = {"bytes": len(data), "sha256": _sha256(data)}

    def add_path(self, relative: str, source: str | Path) -> None:
        """复制一份已有文件并登记哈希；大文件不整体读入内存。"""
        source_path = Path(source)
        if not source_path.is_file():
            raise SeedPackError(f"输入文件不存在: {source_path}")
        target = self._target(relative)
        hasher = hashlib.sha256()
        size = 0
        with source_path.open("rb") as reader, target.open("wb") as writer:
            while True:
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                hasher.update(chunk)
                writer.write(chunk)
        self._files[relative] = {"bytes": size, "sha256": hasher.hexdigest()}

    def set_index(self, document: Mapping[str, Any]) -> None:
        """写入裁剪后的索引，并登记条目数与身份。"""
        entries = document.get("entries")
        if not isinstance(entries, list):
            raise SeedPackError("索引 entries 必须是数组")
        if document.get("game") != self.game:
            raise SeedPackError("索引 game 与快照不一致")
        if document.get("generation") != self.generation:
            raise SeedPackError("索引 generation 与快照不一致")
        if document.get("source") != self.source:
            raise SeedPackError("索引 source 与快照不一致")
        self.add_bytes("index.json", _json_bytes(document))
        self._entry_count = len(entries)

    def set_download(self, data: bytes, *, gzip_compress: bool = True) -> None:
        """写入官方下载清单；默认 gzip 压缩以控制插件包体积。"""
        payload = gzip.compress(data, 6) if gzip_compress else data
        relative = "download/index.json.gz" if gzip_compress else "download/index.json"
        target = self._target(relative)
        target.write_bytes(payload)
        self._download = {
            "path": relative,
            "bytes": len(payload),
            "sha256": _sha256(payload),
            "encoding": "gzip" if gzip_compress else "identity",
        }

    def add_catalog(self, name: str, data: bytes, *, gzip_compress: bool = True) -> None:
        """写入下载所需的官方 catalog，默认压缩。

        catalog 不进入游戏树；安装时由主程序解压到 ``data/cache/<game>/catalog/``，
        文件名保持清单里的 ``catalog_file``，按需下载才能绑定同一份目录。
        """
        if not name or Path(name).name != name or name in {".", ".."}:
            raise SeedPackError(f"catalog 文件名不安全: {name!r}")
        if any(item["name"] == name for item in self._catalogs):
            raise SeedPackError(f"catalog 文件名重复: {name!r}")
        payload = gzip.compress(data, 6) if gzip_compress else data
        relative = f"catalog/{name}.gz" if gzip_compress else f"catalog/{name}"
        target = self._target(relative)
        target.write_bytes(payload)
        record = {
            "path": relative,
            "name": name,
            "bytes": len(payload),
            "sha256": _sha256(payload),
            "encoding": "gzip" if gzip_compress else "identity",
        }
        self._files[relative] = {"bytes": len(payload), "sha256": _sha256(payload)}
        self._catalogs.append(record)

    def build(self, populate) -> dict[str, Any]:
        """清空输出目录后调用 ``populate(writer)``，再写描述文件。

        Args:
            populate: 接收本 writer 的回调；回调内部调用 ``add_path`` /
                ``add_bytes`` / ``set_index`` / ``set_download``。

        Returns:
            dict: 已落盘的 ``seed.json`` 内容。
        """
        self._files.clear()
        self._entry_count = None
        self._download = None
        self._catalogs.clear()
        self._reset()
        populate(self)
        if self._entry_count is None or "index.json" not in self._files:
            raise SeedPackError("快照缺少 index.json")
        descriptor = {
            "schema": SEED_SCHEMA,
            "game": self.game,
            "generation": self.generation,
            "source": self.source,
            "index": "index.json",
            "entry_count": self._entry_count,
            "files": [
                {"path": path, **meta} for path, meta in sorted(self._files.items())
            ],
        }
        if self._download is not None:
            descriptor["download"] = self._download
        if self._catalogs:
            descriptor["catalogs"] = list(self._catalogs)
        target = self.root / "seed.json"
        target.write_bytes(_json_bytes(descriptor))
        return descriptor
