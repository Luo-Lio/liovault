"""库格式类型与字段级契约，公开说明见 ``docs/technical/library-format.md``。

- :data:`SCHEMA` —— 库格式版本;观看层遇到不认识的版本必须**拒绝加载并提示重建**;
- :data:`KINDS` —— 内容维度的资源类别，``kind`` 只允许取其中的值;
- :class:`IncompatibleLibrary` —— 库 ``schema`` 与当前工具不兼容(**不得当成空库**);
- dataclass 家族 —— ``manifest.json`` / ``index.json`` 的字段级契约:
  :class:`LibraryFile`、:class:`SourceRef`、:class:`IndexEntry`、
  :class:`GenerationIndex`、:class:`ManifestGame`、:class:`Manifest`。

每个 dataclass 都提供 ``to_dict`` / ``from_dict``:序列化走 ``dataclasses.asdict``;
反序列化**只接受本 dataclass 声明的字段名(白名单)**,未知键一律忽略,
缺字段按声明的默认值补齐,无默认值的字段缺失即报错。
"""

import copy
import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# 库格式版本:不兼容即拒绝加载，公开说明见 ``docs/technical/library-format.md``。
SCHEMA = 1

# 内容维度的资源类别(跨游戏并集,各游戏在 game.json 与分类器里声明自己产出的子集;TSKX 的
# 各游戏在 game.json 与分类器里声明自己产出的子集。识别不到的段归 `other` 并记 tags。
# 旧代际里出现过的 kind 读取时按索引里存的值原样保留(只有写入才校验),重新采集后自然消失。
KINDS = frozenset({
    "story", "chara", "charastand", "picturebook", "cutin", "anim",
    "bg", "icon", "voice", "bgm", "bgv", "se", "emo", "live2d", "spine",
    "ui", "font", "other", "effect",
})


class IncompatibleLibrary(RuntimeError):
    """库 ``schema`` 与当前工具不兼容(要求重建;**不等于空库**)。"""


def _pick_fields(
    cls: type, data: Mapping[str, Any], defaults: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """按 ``cls`` 的字段白名单从 ``data`` 取出构造参数。

    Args:
        cls: 目标 dataclass 类型。
        data: 反序列化得到的原始字典(未知键被忽略)。
        defaults: 可选的缺省值表;缺失字段既不在 ``data`` 也不在 ``defaults`` 中即报错。

    Returns:
        dict[str, Any]: 可直接 ``cls(**kwargs)`` 的关键字参数字典。

    Raises:
        ValueError: 必填字段缺失。

    复杂度:
        时间 O(字段数),空间 O(字段数)。
    """
    defaults = defaults or {}
    kwargs: dict[str, Any] = {}
    for field_info in dataclasses.fields(cls):
        name = field_info.name
        if name in data:
            kwargs[name] = data[name]
        elif name in defaults:
            kwargs[name] = defaults[name]
        else:
            raise ValueError(f"{cls.__name__} 缺少字段: {name!r}")
    return kwargs


def _nested(cls: type, value: Any) -> Any:
    """把 ``value`` 转成 ``cls`` 实例(已是实例则原样返回)。

    Args:
        cls: 目标 dataclass 类型。
        value: 待转换的值(通常为 dict)。

    Returns:
        Any: ``cls`` 实例。

    Raises:
        ValueError: ``value`` 既不是 ``cls`` 实例也不是对象(dict)。

    复杂度:
        时间/空间 O(1)(不含递归转换)。
    """
    if isinstance(value, cls):
        return value
    if isinstance(value, Mapping):
        return cls.from_dict(value)  # type: ignore[attr-defined]
    raise ValueError(f"{cls.__name__} 字段类型不符: {value!r}")


def _nested_list(cls: type, values: Any) -> list[Any]:
    """把 ``values`` 逐项转成 ``cls`` 实例列表。

    Args:
        cls: 目标 dataclass 类型。
        values: 待转换的序列(通常为 list[dict])。

    Returns:
        list: ``cls`` 实例列表。

    Raises:
        ValueError: ``values`` 不是序列。

    复杂度:
        时间 O(len(values)),空间同阶。
    """
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{cls.__name__} 字段类型不符(期望列表): {values!r}")
    return [_nested(cls, item) for item in values]


@dataclass
class LibraryFile:
    """代际内的一个已落盘文件。

    Attributes:
        path: 相对**代际根**的 POSIX 路径(禁止 ``..`` 与绝对路径)。
        role: 文件角色(texture / atlas / skel / audio / text 等)。
        bytes: 文件字节数。
        sha256: 文件内容的 SHA-256 十六进制摘要(64 位小写)。
    """

    path: str
    role: str
    bytes: int
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典。"""
        return {
            "path": self.path,
            "role": self.role,
            "bytes": self.bytes,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LibraryFile":
        """从字典反序列化(只认白名单字段)。

        Args:
            data: 含 ``path/role/bytes/sha256`` 的字典。

        Returns:
            LibraryFile: 反序列化结果。

        Raises:
            ValueError: 必填字段缺失。
        """
        for name in ("path", "role", "bytes", "sha256"):
            if name not in data:
                raise ValueError(f"LibraryFile 缺少字段: {name!r}")
        return cls(
            path=data["path"],
            role=data["role"],
            bytes=data["bytes"],
            sha256=data["sha256"],
        )


@dataclass
class SourceRef:
    """代际的源身份(用于漂移检测)。

    Attributes:
        asset_version: 游戏资源版本(可排序)。
        catalog_hash: 目录清单哈希。
    """

    asset_version: str
    catalog_hash: str

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典。"""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceRef":
        """从字典反序列化(只认白名单字段)。

        Args:
            data: 含 ``asset_version/catalog_hash`` 的字典。

        Returns:
            SourceRef: 反序列化结果。

        Raises:
            ValueError: 必填字段缺失。
        """
        return cls(**_pick_fields(cls, data))


@dataclass
class IndexEntry:
    """``index.json`` 中的一个资源条目(一个 key 可导出多个文件)。

    Attributes:
        key: 资源的 location key。
        kind: :data:`KINDS` 之一。
        group: 资源组(如 ``st_1001001``)。
        tags: 附加分类标记(未识别段、原分类等)。
        files: 该条目产出的全部文件(相对代际根)。
        source_bundles: 源包 ``{name, sha256}`` 列表(复数:一个资源可跨多包)。
        depends_on: 依赖的 key 列表(**原样保留,不裁剪**)。
        complete: 依赖是否齐全(且至少产出一个文件)。
        ext: 观看扩展声明(仅数据,不含代码)。
        closure_issues: bundle 闭包的未决项(``unresolved:<bundle>`` /
            ``truncated:<bundle>``);非空表示该条目**不可播**。放在末尾并带默认值,
            以便既有按位置构造的调用不变。
    """

    key: str
    kind: str
    group: str
    tags: list[str]
    files: list[LibraryFile]
    source_bundles: list[dict[str, str]]
    depends_on: list[str]
    complete: bool
    ext: dict[str, Any]
    closure_issues: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典(嵌套 ``files`` 一并转换)。

        返回的容器都是新对象:调用方常拿它做 ``from_dict`` 克隆后再改，
        不能与条目内部的可变字段共享引用。
        """
        return {
            "key": self.key,
            "kind": self.kind,
            "group": self.group,
            "tags": list(self.tags),
            "files": [item.to_dict() for item in self.files],
            "source_bundles": [dict(item) for item in self.source_bundles],
            "depends_on": list(self.depends_on),
            "complete": self.complete,
            "ext": copy.deepcopy(self.ext) if self.ext else {},
            "closure_issues": list(self.closure_issues),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IndexEntry":
        """从字典反序列化(只认白名单字段,``files`` 递归转换)。

        Args:
            data: ``index.json`` 中的条目字典。

        Returns:
            IndexEntry: 反序列化结果。

        Raises:
            ValueError: ``key/kind/group`` 缺失,或 ``files`` 不是序列。
        """
        for name in ("key", "kind", "group"):
            if name not in data:
                raise ValueError(f"IndexEntry 缺少字段: {name!r}")
        return cls(
            key=data["key"],
            kind=data["kind"],
            group=data["group"],
            tags=data.get("tags", []),
            files=_nested_list(LibraryFile, data.get("files", [])),
            source_bundles=data.get("source_bundles", []),
            depends_on=data.get("depends_on", []),
            complete=data.get("complete", False),
            ext=data.get("ext", {}),
            closure_issues=data.get("closure_issues", []),
        )


@dataclass
class GenerationIndex:
    """``generations/<game>/<generation>/index.json`` 的字段级契约。

    Attributes:
        schema: 库格式版本,必须等于 :data:`SCHEMA`。
        game: 游戏 id。
        generation: 代际 id(如 ``g0001``)。
        source: 源身份(用于漂移检测)。
        entries: 该代际的全部资源条目。
    """

    schema: int
    game: str
    generation: str
    source: SourceRef
    entries: list[IndexEntry]

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典(嵌套 ``source/entries`` 一并转换)。"""
        return {
            "schema": self.schema,
            "game": self.game,
            "generation": self.generation,
            "source": self.source.to_dict(),
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "GenerationIndex":
        """从字典反序列化(只认白名单字段,``source/entries`` 递归转换)。

        Args:
            data: ``index.json`` 解析出的字典。

        Returns:
            GenerationIndex: 反序列化结果。

        Raises:
            ValueError: ``schema/game/generation/source`` 缺失或类型不符。
        """
        for name in ("schema", "game", "generation", "source"):
            if name not in data:
                raise ValueError(f"GenerationIndex 缺少字段: {name!r}")
        return cls(
            schema=data["schema"],
            game=data["game"],
            generation=data["generation"],
            source=_nested(SourceRef, data["source"]),
            entries=_nested_list(IndexEntry, data.get("entries", [])),
        )


@dataclass
class ManifestGame:
    """``manifest.json`` 中某个游戏的当前代际指针。

    Attributes:
        id: 游戏 id。
        generation: 当前激活的代际 id。
        path: 当前游戏根目录(相对库根,旧布局如 ``generations/tskx/g0001``)。
        source_asset_version: 该代际的源资源版本。
        entry_count: 条目数。
        complete: 该代际是否完整。
        index: 当前索引文件(相对库根);旧清单缺失时为空字符串。
        metadata: 该代际是否只有发布时目录快照、没有实际素材。缺省 ``False``,
            旧清单不需要补字段。
    """

    id: str
    generation: str
    path: str
    source_asset_version: str
    entry_count: int
    complete: bool
    index: str = ""
    metadata: bool = False

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典。"""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ManifestGame":
        """从字典反序列化(只认白名单字段)。

        Args:
            data: ``manifest.json`` 中 ``games[]`` 的条目字典。

        Returns:
            ManifestGame: 反序列化结果。

        Raises:
            ValueError: 必填字段缺失。
        """
        return cls(**_pick_fields(cls, data, {"index": "", "metadata": False}))


@dataclass
class Manifest:
    """``manifest.json``(库内**唯一可变文件**)的字段级契约。

    Attributes:
        schema: 库格式版本,必须等于 :data:`SCHEMA`。
        tool_version: 生成该清单的工具版本(``x.y.z``)。
        generated_at: ISO8601 时间戳。
        games: 各游戏的当前代际指针。
    """

    schema: int
    tool_version: str
    generated_at: str
    games: list[ManifestGame]

    def to_dict(self) -> dict[str, Any]:
        """序列化为可 JSON 落盘的字典(嵌套 ``games`` 一并转换)。"""
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Manifest":
        """从字典反序列化(只认白名单字段,``games`` 递归转换)。

        Args:
            data: ``manifest.json`` 解析出的字典。

        Returns:
            Manifest: 反序列化结果。

        Raises:
            ValueError: ``schema/tool_version/generated_at`` 缺失,或 ``games`` 不是序列。
        """
        kwargs = _pick_fields(cls, data, {"games": []})
        kwargs["games"] = _nested_list(ManifestGame, kwargs["games"])
        return cls(**kwargs)
