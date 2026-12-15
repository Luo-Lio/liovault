"""采集范围的数据模型与条目筛选规则。"""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScopeAlternative:
    """一组「且」条件;多个候选之间取「或」。

    每个字段为空时不限制该维度。``groups`` 与 ``sections`` 在候选内部取交集
    (与 :class:`Scope` 顶层的组段 OR 语义不同),便于精确表达
    「头像子前缀」或「若干剧情段」这类并集。

    Args:
        groups: 命中的资源组。
        sections: 命中的资源段(比较时折叠大小写)。
        kinds: 命中的条目 kind。
        prefixes: 命中的资源键前缀。
        keys: 命中的精确资源键。
    """

    groups: tuple[str, ...] = ()
    sections: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """校验各维度都是非空字符串元组。

        Raises:
            ValueError: 任一维度不是元组,或含空字符串、非字符串项。

        复杂度:
            时间 O(条件总数),空间 O(1)。
        """
        for name in ("groups", "sections", "kinds", "prefixes", "keys"):
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise ValueError(f"alternatives.{name} 必须是字符串元组")
            if any(not isinstance(item, str) or not item for item in values):
                raise ValueError(f"alternatives.{name} 的每一项都必须是非空字符串")

    def matches(self, *, group: str, section: str, kind: str, key: str) -> bool:
        """条目是否命中这组条件(各维度取交集)。

        Args:
            group: 条目资源组。
            section: 条目资源段(已折叠大小写)。
            kind: 条目 kind(已折叠大小写)。
            key: 资源键。

        Returns:
            bool: 所有已给出的维度都命中时为真。

        复杂度:
            时间 O(条件数),空间 O(条件数)。
        """
        return (
            (not self.groups or group in self.groups)
            and (
                not self.sections
                or any(section == item.lower() for item in self.sections)
            )
            and (
                not self.kinds
                or any(kind == item.lower() for item in self.kinds)
            )
            and (not self.prefixes or any(key.startswith(item) for item in self.prefixes))
            and (not self.keys or key in self.keys)
        )


@dataclass(frozen=True)
class Scope:
    """一次采集的范围与质量层筛选条件。

    Args:
        groups: 命中的资源组；空集合不按组限制。
        sections: 命中的资源段；空集合不按段限制。
        limit: 每个 section 最多保留的条目数；0 表示不设上限，负值表示空范围。
        quality: 质量路径段出现时必须匹配的质量层；``all`` 表示接受所有已识别质量。
        layer: 成人层路径段出现时必须匹配的层；``all`` 表示接受 ``general`` 与 ``adult``。
        kinds: 命中的条目 kind；空集合不按 kind 收窄。
        prefixes: 命中的资源键前缀；空元组不收窄。前缀之间取**并集**,再与其余条件
            取交集;按 ``str.startswith`` 判定(不做 glob、不折叠大小写),命中 0 条
            即空范围(不是错误)。
        keys: 命中的资源键；空元组不按键收窄。键之间取并集,并与其他范围条件取交集。
        alternatives: 候选条件组；非空时条目必须命中至少一组,再与其余条件取交集。
    """

    groups: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    limit: int = 0
    quality: str = "HighQuality"
    layer: str = "general"
    kinds: list[str] = field(default_factory=list)
    prefixes: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    alternatives: tuple[ScopeAlternative, ...] = ()

    def __post_init__(self) -> None:
        """校验 kind、前缀与精确键收窄条件,避免非法输入静默退化为全量采集。

        Raises:
            ValueError: ``kinds`` 不是列表,或包含空字符串、非字符串元素;
                ``prefixes`` 不是元组,或包含空字符串、非字符串元素。
                ``keys`` 不是元组,或包含空字符串、非字符串元素。

        复杂度:
            时间 O(K + P + E),空间 O(1),K 为 kind 条件数量、P 为前缀数量、E 为键数量。
        """
        if not isinstance(self.kinds, list):
            raise ValueError("kinds 必须是字符串列表")
        if any(not isinstance(item, str) or not item for item in self.kinds):
            raise ValueError("kinds 的每一项都必须是非空字符串")
        if not isinstance(self.prefixes, tuple):
            raise ValueError("prefixes 必须是字符串元组")
        if any(not isinstance(item, str) or not item for item in self.prefixes):
            raise ValueError("prefixes 的每一项都必须是非空字符串")
        if not isinstance(self.keys, tuple):
            raise ValueError("keys 必须是字符串元组")
        if any(not isinstance(item, str) or not item for item in self.keys):
            raise ValueError("keys 的每一项都必须是非空字符串")
        if not isinstance(self.alternatives, tuple) or any(
            not isinstance(item, ScopeAlternative) for item in self.alternatives
        ):
            raise ValueError("alternatives 必须是 ScopeAlternative 元组")


def _quality_matches(key: str, scope: Scope) -> bool:
    """检查资源键中的质量段与成人层是否匹配范围。

    Args:
        key: 资源 location key。
        scope: 当前范围;``quality == "all"`` 与 ``layer == "all"`` 分别表示带对应段的键
            全部接受(离线 DOTABYSS 完整 catalog 重建时使用)。

    Returns:
        bool: 没有对应段时不限制;出现对应段时必须命中 scope 的单值或 ``all``。

    复杂度:
        时间 O(路径段数)，空间 O(路径段数)。
    """
    parts = set(key.split("/"))
    qualities = {"HighQuality", "LowQuality"} & parts
    layers = {"general", "adult"} & parts
    return (not qualities or scope.quality == "all" or all(value == scope.quality for value in qualities)) and (
        scope.layer == "all" or not layers or all(value == scope.layer for value in layers)
    )


def _is_full_scope(scope: Scope) -> bool:
    """判断范围是否明确覆盖所有 group、section、kind、key、质量和成人层。

    Args:
        scope: 采集范围。

    Returns:
        bool: 只有 groups/sections/kinds/prefixes/keys/alternatives 均未收窄、
        limit=0、quality/layer 均为 ``all`` 时返回真。

    复杂度:
        时间/空间 O(1)。
    """
    return (
        not scope.groups
        and not scope.sections
        and scope.limit == 0
        and scope.quality == "all"
        and scope.layer == "all"
        and not scope.kinds
        and not scope.prefixes
        and not scope.keys
        and not scope.alternatives
    )


def _select_entries(entries: list[dict[str, Any]], scope: Scope) -> list[dict[str, Any]]:
    """按组、段、kind、精确键、键前缀、质量层和每段上限确定性选择下载条目。

    Args:
        entries: 下载清单条目。
        scope: 选择范围；kind、keys 与 prefixes 条件在组段范围结果上继续收窄。

    Returns:
        list[dict[str, Any]]: 排序并截断后的清单条目。

    复杂度:
        时间 O(N log N)，空间 O(N)，N 为清单条目数。
    """
    groups, sections = set(scope.groups), {value.lower() for value in scope.sections}
    kinds = {value.lower() for value in scope.kinds}
    keys = set(scope.keys)
    candidates = []
    for entry in entries:
        group = str(entry.get("group", ""))
        section = str(entry.get("section", "")).lower()
        kind = str(entry.get("kind", "")).lower()
        key = str(entry.get("key", ""))
        group_hit = not groups or group in groups
        section_hit = not sections or section in sections
        # 两种范围条件均提供时按 OR 命中；只提供一种时等价于该条件过滤。
        if groups and sections:
            in_scope = group in groups or section in sections
        else:
            in_scope = group_hit and section_hit
        # kind 与前缀都是在原有组/段范围结果上的 AND 收窄,空集合不增加条件。
        kind_hit = not kinds or kind in kinds
        # 前缀之间取并集(命中任一项即可),再与其余条件取交集;命中 0 条即空范围。
        prefix_hit = not scope.prefixes or any(key.startswith(item) for item in scope.prefixes)
        # 精确键之间取并集,再与组段、kind、前缀和质量层条件取交集。
        key_hit = not keys or key in keys
        # 候选组之间取并集,每组内部取交集;再与顶层条件取交集。
        alternative_hit = not scope.alternatives or any(
            item.matches(group=group, section=section, kind=kind, key=key)
            for item in scope.alternatives
        )
        if (
            in_scope and kind_hit and prefix_hit and key_hit
            and alternative_hit and _quality_matches(key, scope)
        ):
            candidates.append(entry)
    candidates.sort(key=lambda item: (
        str(item.get("section", "")), str(item.get("group", "")),
        str(item.get("key", "")), str(item.get("role", "")),
    ))
    # 0 是 API 的默认值，表示不设上限；负数显式表示空范围，避免把
    # 非法上限误当成全量采集。
    if scope.limit < 0:
        return []
    if scope.limit == 0:
        return candidates
    counts: dict[str, int] = {}
    selected: list[dict[str, Any]] = []
    for entry in candidates:
        section = str(entry.get("section", "")).lower()
        if counts.get(section, 0) >= scope.limit:
            continue
        counts[section] = counts.get(section, 0) + 1
        selected.append(entry)
    return selected
