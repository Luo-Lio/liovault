"""资源包导入的游戏级契约：选择分类、剧情分组与包内必需文件。

前端弹窗、任务校验和导入器共用同一份定义，避免三处各写一套分类。
这里只描述共享选择结构；每款插件通过 ``import_profile`` 能力声明自己的选择口径，
具体资源展开由该插件的导入能力实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.module import optional_capability


@dataclass(frozen=True)
class ImportProfile:
    """一款游戏的资源包导入契约。"""

    game: str
    #: 允许在角色上勾选的分类；顺序即前端展示顺序。
    categories: tuple[str, ...]
    #: 与角色同级的剧情分组 ``(id, 标签)``；顺序即任务里的顺序。
    story_groups: tuple[tuple[str, str], ...]
    #: 是否有独立的界面素材分组。
    supports_ui: bool
    #: 包内必需文件 ``(名称, 相对包根路径)``；导入器据此定位包根。
    package_files: tuple[tuple[str, str], ...]
    #: 导入后是否重新生成代际观看层分片 ``view/<kind>.json``。
    view_shards: bool

    @property
    def category_set(self) -> frozenset[str]:
        """返回分类集合，便于成员判断。"""
        return frozenset(self.categories)

    @property
    def story_group_ids(self) -> tuple[str, ...]:
        """返回剧情分组 id，按契约顺序。"""
        return tuple(group_id for group_id, _label in self.story_groups)

    def category_text(self) -> str:
        """返回用斜杠连接的分类名，供错误文案使用。"""
        return "/".join(self.categories)

    def story_group_text(self) -> str:
        """返回用斜杠连接的剧情分组 id，供错误文案使用。"""
        return "/".join(self.story_group_ids)


def profile_for(game: Any, module: Any) -> ImportProfile | None:
    """从插件入口读取导入契约；未声明能力的游戏返回 ``None``。

    Args:
        game: 游戏 id。
        module: 已注册的插件入口对象。

    Returns:
        ImportProfile | None: 对应契约；未声明能力或未知游戏为 ``None``。

    Raises:
        TypeError: 插件返回值不是该游戏的 ``ImportProfile``。
    """
    if not isinstance(game, str) or not game:
        return None
    factory = optional_capability(module, "import_profile")
    if not callable(factory):
        return None
    profile = factory()
    if not isinstance(profile, ImportProfile) or profile.game != game:
        raise TypeError(f"游戏模块 {game!r} 的 import_profile 返回值无效")
    if (
        not isinstance(profile.categories, tuple)
        or any(not isinstance(item, str) or not item for item in profile.categories)
        or len(set(profile.categories)) != len(profile.categories)
        or not isinstance(profile.story_groups, tuple)
        or any(
            not isinstance(group, tuple)
            or len(group) != 2
            or any(not isinstance(value, str) or not value for value in group)
            for group in profile.story_groups
        )
        or len(set(profile.story_group_ids)) != len(profile.story_group_ids)
        or type(profile.supports_ui) is not bool
        or not isinstance(profile.package_files, tuple)
        or any(
            not isinstance(item, tuple)
            or len(item) != 2
            or any(not isinstance(value, str) or not value for value in item)
            for item in profile.package_files
        )
        or len({item[0] for item in profile.package_files}) != len(profile.package_files)
        or type(profile.view_shards) is not bool
    ):
        raise TypeError(f"游戏模块 {game!r} 的 import_profile 字段无效")
    return profile


def _unique_strings(value: Any, label: str) -> list[str]:
    """校验非空字符串数组并去重，顺序按首次出现。"""
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组")
    result: list[str] = []
    for position, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label}[{position}] 必须是非空字符串")
        text = item.strip()
        if text not in result:
            result.append(text)
    return result


def validate_import_selection(raw: Any, profile: ImportProfile) -> dict:
    """按游戏契约校验并归一化 ``import_selection``。

    结构统一为 ``{characters, story_groups, ui}``。同一角色重复出现时分类取
    并集；剧情分组按契约顺序去重；不支持界面素材的游戏只接受 ``ui=false``。

    Args:
        raw: 原始选择对象。
        profile: 目标游戏的导入契约。

    Returns:
        dict: 归一化后的选择对象。

    Raises:
        ValueError: 结构、角色 id、分类、剧情分组或 ui 不合法。

    复杂度:
        时间 O(角色数 × 分类数 + 分组数)，空间同阶。
    """
    if not isinstance(raw, dict):
        raise ValueError("import_selection 必须是对象")
    if set(raw) != {"characters", "story_groups", "ui"}:
        raise ValueError("import_selection 的键必须正好是 characters、story_groups 和 ui")
    if not isinstance(raw["ui"], bool):
        raise ValueError("import_selection.ui 必须是布尔值")
    if raw["ui"] and not profile.supports_ui:
        raise ValueError(f"{profile.game} 没有界面素材分组，import_selection.ui 必须是 false")

    story_groups = _unique_strings(
        raw["story_groups"], "import_selection.story_groups"
    )
    invalid_groups = [
        group for group in story_groups if group not in profile.story_group_ids
    ]
    if invalid_groups:
        if not profile.story_group_ids:
            raise ValueError(f"{profile.game} 没有剧情分组，story_groups 必须是空数组")
        raise ValueError(
            f"import_selection.story_groups 含未知小组: {invalid_groups[0]!r}"
        )
    selected_groups = set(story_groups)
    normalized_groups = [
        group_id for group_id in profile.story_group_ids if group_id in selected_groups
    ]

    entries = raw["characters"]
    if not isinstance(entries, list):
        raise ValueError("import_selection.characters 必须是数组")
    allowed_categories = profile.category_set
    merged: dict[str, list[str]] = {}
    for index, item in enumerate(entries):
        label = f"import_selection.characters[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        if set(item) != {"id", "categories"}:
            raise ValueError(f"{label} 的键必须正好是 id 和 categories")
        character_id = item["id"]
        if not isinstance(character_id, str) or not character_id.strip():
            raise ValueError(f"{label}.id 必须是非空字符串")
        categories = _unique_strings(item["categories"], f"{label}.categories")
        invalid = [category for category in categories if category not in allowed_categories]
        if invalid:
            raise ValueError(
                f"{label}.categories 含未知分类: {invalid[0]!r}"
            )
        owned = merged.setdefault(character_id.strip(), [])
        for category in categories:
            if category not in owned:
                owned.append(category)

    if (
        not any(categories for categories in merged.values())
        and not normalized_groups
        and not raw["ui"]
    ):
        raise ValueError("没有选择任何资源")
    return {
        "characters": [
            {"id": character_id, "categories": categories}
            for character_id, categories in merged.items()
        ],
        "story_groups": normalized_groups,
        "ui": raw["ui"],
    }
