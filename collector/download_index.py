"""下载清单读取、测量继承与回填逻辑。"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from core.fsutil import atomic_write_json


class IndexMissing(FileNotFoundError):
    """下载清单不存在，采集不能开始。"""


def read_download_index(path: Path) -> dict[str, Any]:
    """读取并做最小结构校验的下载清单。

    Args:
        path: 下载清单 JSON 路径。

    Returns:
        dict[str, Any]: 清单对象。

    Raises:
        IndexMissing: 路径不存在。
        ValueError: 顶层不是对象或 entries 不是列表。

    复杂度:
        时间/空间 O(清单大小)。
    """
    if not path.is_file():
        raise IndexMissing(f"下载清单不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError(f"下载清单格式不合法: {path}")
    return data


def bundle_ref_map(entries: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按包名合并清单中的 bundle 引用，保留首次出现的预期哈希。

    Args:
        entries: 下载清单条目。

    Returns:
        dict[str, dict[str, Any]]: 包名到引用对象的映射。

    复杂度:
        时间/空间 O(R)，R 为引用数量。
    """
    result: dict[str, dict[str, Any]] = {}
    for entry in entries:
        for ref in entry.get("bundle_refs", []):
            name = str(ref.get("name", ""))
            if not name:
                continue
            if name not in result or (
                not str(result[name].get("sha256", "")) and str(ref.get("sha256", ""))
            ):
                result[name] = ref
    return result


#: 下载清单回填的串行化锁。任务管理器为每个任务开一个线程且不限制并发,
#: 两个任务同时「读—改—写」同一份清单会交错写坏 JSON(实测会出现两份文档首尾拼接),
#: 所以在进程内用一把锁,写盘再走临时文件 + 原子替换。
_DOWNLOAD_INDEX_LOCK = threading.Lock()


def merge_bundle_measurements(
    previous: dict[str, Any], document: dict[str, Any], *, mark_inherited: bool = False
) -> int:
    """把旧下载清单里实测的包字节数与 SHA-256 补进新清单。

    ``dsv index`` 会按 catalog 重建下载清单；catalog 本身不带包摘要，重建后若
    直接覆盖旧清单，下一次增量采集会因为摘要缺失而重新导出全部条目。这里按包名
    继承旧清单的实测值，仅填补新清单里仍为空的摘要，不覆盖已有值。索引回填
    可能只有摘要没有字节数，此时只继承 SHA-256；复用判定只比较包名与摘要。

    ``mark_inherited=True`` 时给补入的引用加 ``sha256Inherited``，表示摘要来自
    上一版本而不是本次官方清单。下载阶段对这些引用不做预期哈希校验，官方同名
    重发内容时接受实测新哈希并回写清单。

    Args:
        previous: 旧下载清单对象。
        document: 待写入的新下载清单对象；函数就地修改它的 ``bundle_refs``。
        mark_inherited: 是否标记补入的引用为跨版本继承。

    Returns:
        int: 实际补入的引用数量。

    复杂度:
        时间 O(两份清单的引用数)，空间 O(旧清单引用数)。
    """
    measured: dict[str, tuple[int | None, str]] = {}
    for entry in previous.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        for ref in entry.get("bundle_refs") or []:
            if not isinstance(ref, dict):
                continue
            name = ref.get("name")
            size = ref.get("bytes")
            digest = ref.get("sha256")
            if (
                isinstance(name, str)
                and name
                and isinstance(digest, str)
                and len(digest) == 64
            ):
                known_size = size if isinstance(size, int) and size > 0 else None
                measured.setdefault(name, (known_size, digest))
    filled = 0
    for entry in document.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        for ref in entry.get("bundle_refs") or []:
            if not isinstance(ref, dict) or ref.get("sha256"):
                continue
            values = measured.get(str(ref.get("name", "")))
            if values is None:
                continue
            size, digest = values
            ref["sha256"] = digest
            if size is not None:
                ref["bytes"] = size
            if mark_inherited:
                ref["sha256Inherited"] = True
            filled += 1
    return filled


def merge_index_measurements(
    index_document: dict[str, Any], document: dict[str, Any], *, mark_inherited: bool = False
) -> int:
    """把当前代际索引记录的 bundle SHA-256 补进重建后的下载清单。

    旧清单本身可能没有测量值：上一次刷新可能发生在摘要继承修复之前，或者清单
    被手工替换过。索引里的 ``source_bundles`` 来自上一次成功采集，包名与
    SHA-256 仍是判断包未变化的可靠依据；索引没有包字节数，留空即可。

    ``mark_inherited=True`` 时给补入的引用加 ``sha256Inherited``，语义同
    :func:`merge_bundle_measurements`：官方同名重发时由下载阶段接受新哈希。

    Args:
        index_document: 当前激活代际的索引 JSON 对象。
        document: 待写入的新下载清单对象；函数就地修改它的 ``bundle_refs``。
        mark_inherited: 是否标记补入的引用为跨版本继承。

    Returns:
        int: 实际补入的引用数量。

    复杂度:
        时间 O(索引条目数 + 新清单引用数)，空间 O(索引里的包名数)。
    """
    digests: dict[str, str] = {}
    for entry in index_document.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        for ref in entry.get("source_bundles") or []:
            if not isinstance(ref, dict):
                continue
            name = ref.get("name")
            digest = ref.get("sha256")
            if (
                isinstance(name, str)
                and name
                and isinstance(digest, str)
                and len(digest) == 64
            ):
                digests.setdefault(name, digest)
    filled = 0
    for entry in document.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        for ref in entry.get("bundle_refs") or []:
            if not isinstance(ref, dict) or ref.get("sha256"):
                continue
            digest = digests.get(str(ref.get("name", "")))
            if digest is None:
                continue
            ref["sha256"] = digest
            if mark_inherited:
                ref["sha256Inherited"] = True
            filled += 1
    return filled


def latest_download_index(doc: dict[str, Any], path: Path) -> dict[str, Any]:
    """取磁盘上最新的下载清单;读不出来时退回调用方手里的对象。

    Args:
        doc: 兜底清单对象。
        path: 下载清单路径。

    Returns:
        dict[str, Any]: 可安全回填并写回的清单对象。
    """
    try:
        fresh = read_download_index(path)
    except (IndexMissing, OSError, ValueError):
        return doc
    if not isinstance(fresh.get("entries"), list):
        return doc
    return fresh


def write_back_bundle_refs(
    doc: dict[str, Any], measured: dict[str, tuple[int, str]], path: Path
) -> None:
    """把下载后实测包字节数和 SHA-256 回填到下载清单。

    并发安全:多个采集任务会同时回填同一份清单。这里在锁内**重新读一遍**磁盘上的
    当前清单再合并,只写自己测到的包,不覆盖别的任务刚写的值;落盘用同目录临时
    文件 + :func:`os.replace`,任何一个时刻磁盘上都是一份完整 JSON。

    Args:
        doc: 本任务开始时读到的下载清单对象;仅当磁盘清单读不出来时作为兜底。
        measured: 包名到 ``(bytes, sha256)`` 的测量值。
        path: 下载清单文件路径。

    Returns:
        None

    Raises:
        OSError: 临时文件写入或替换失败。

    复杂度:
        时间 O(R + 清单大小)，空间 O(清单大小)。
    """
    with _DOWNLOAD_INDEX_LOCK:
        target = latest_download_index(doc, path)
        # 两份都要回填:磁盘副本供下一次采集比对新旧 bundle 摘要,内存副本供本次
        # 新索引记录 source_bundles(否则新索引里的摘要永远是空的,下次无法判断包有没有变)。
        for current in (doc, target) if target is not doc else (doc,):
            for entry in current.get("entries") or []:
                for ref in entry.get("bundle_refs") or []:
                    values = measured.get(str(ref.get("name", "")))
                    if values is not None:
                        ref["bytes"], ref["sha256"] = values
                        # 已有实测值,不再是继承来的摘要。
                        ref.pop("sha256Inherited", None)
        atomic_write_json(path, target)
