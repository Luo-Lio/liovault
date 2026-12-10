"""主机与任务 API 测试用的假插件入口。

内置游戏移出主仓后，host 测试不能再依赖真实游戏包。这里提供最小可用的
``GameModule`` 形状与导入能力，只覆盖任务校验、导入扫描与注册表加载所需的
字段；资源展开与派生重建由插件仓自己的测试覆盖。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from core.library.import_profile import ImportProfile


class FakeGameModule:
    """带可选导入能力的假游戏模块。"""

    def __init__(
        self,
        game: str,
        categories: tuple[str, ...],
        *,
        story_groups: tuple[tuple[str, str], ...] = (),
        supports_ui: bool = False,
        package_files: tuple[tuple[str, str], ...] = (
            ("catalog", "derived/catalog.json"),
        ),
        view_shards: bool = False,
    ) -> None:
        """保存导入契约并留空其余能力。"""
        self._profile = ImportProfile(
            game=game,
            categories=categories,
            story_groups=story_groups,
            supports_ui=supports_ui,
            package_files=package_files,
            view_shards=view_shards,
        )

    def discover(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不调用资源发现。"""

    def parse_catalog(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不解析真实 catalog。"""

    def classify(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不分类真实资源键。"""

    def plan_dependencies(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不生成下载计划。"""

    def convert(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不转换资源。"""

    def build_story(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不构建剧情。"""

    def native_ui(self, *args: Any, **kwargs: Any) -> None:
        """占位：测试不导出原生界面。"""

    def import_profile(self) -> ImportProfile:
        """返回本测试模块的导入契约。"""
        return self._profile

    def import_load(
        self, reader: Any, index: Any, catalog: Any
    ) -> dict[str, Any]:
        """原样返回包内 catalog，供扫描路由继续。"""
        return {"catalog": catalog}

    def import_scan(
        self, reader: Any, index: Any, docs: dict[str, Any]
    ) -> dict[str, Any]:
        """返回空概要；路由测试只关心外层文档。"""
        return {}

    def import_select(
        self,
        reader: Any,
        index: Any,
        docs: dict[str, Any],
        selection: Any,
        story_groups: Any,
        ui: bool,
    ) -> tuple[list[Any], dict[str, bytes], list[str], list[str]]:
        """占位：任务提交不会执行导入。"""
        return [], {}, [], []

    def import_derive(
        self,
        final_index: Any,
        docs: Any,
        local_index: Any,
        local_docs: Any,
        selection: Any,
        staged_paths: Any,
        library_root: Any,
        generation: str,
        source: Any,
    ) -> dict[str, bytes]:
        """占位：任务提交不会执行导入。"""
        return {}


DOTABYSS = FakeGameModule(
    "dotabyss",
    ("sprites", "voice", "story", "r18"),
    story_groups=(("main", "主线剧情"), ("side", "支线剧情")),
    supports_ui=True,
    view_shards=True,
)

TSKX = FakeGameModule(
    "tskx",
    ("sprites", "voice", "story"),
    story_groups=(("main", "主线剧情"), ("event", "活动剧情")),
    package_files=(
        ("book", "derived/book.json"),
        ("story", "derived/story.json"),
    ),
)

AOHARU = FakeGameModule("aoharu", ("story", "card", "photo"))


def _expand_story_selection(
    derived_root: Any, entries: list[dict[str, Any]], story_keys: list[str]
) -> tuple[list[str], list[str], list[str]]:
    """假剧情展开：原样返回剧情键，不报告缺失。"""
    return list(story_keys), [], []


DOTABYSS.expand_story_selection = _expand_story_selection

MODULES = {"dotabyss": DOTABYSS, "tskx": TSKX, "aoharu": AOHARU}


class FakePluginManager:
    """只实现注册表与发现流程读取的插件管理器。"""

    def __init__(self, entries: dict[str, str]) -> None:
        """保存 ``游戏 id -> 入口`` 映射。"""
        self._entries = dict(entries)
        self._plugins = [
            SimpleNamespace(
                id=game,
                manifest=SimpleNamespace(entry=entry),
            )
            for game, entry in sorted(self._entries.items())
        ]

    def plugins(self) -> list[Any]:
        """返回按 id 排序的假插件。"""
        return list(self._plugins)

    def ids(self) -> set[str]:
        """返回假插件 id 集合。"""
        return set(self._entries)

    def get(self, game_id: str) -> Any | None:
        """按 id 取假插件。"""
        return next(
            (plugin for plugin in self._plugins if plugin.id == game_id), None
        )

    def game_meta_path(self, game_id: str) -> None:
        """假插件没有 ``game.json``。"""
        return None

    def viewer_for(self, game_id: str) -> None:
        """假插件没有自带观看层。"""
        return None


def plugin_manager() -> FakePluginManager:
    """构造覆盖三款测试游戏的假插件管理器。"""
    return FakePluginManager(
        {
            "dotabyss": "tests.fake_plugins:DOTABYSS",
            "tskx": "tests.fake_plugins:TSKX",
            "aoharu": "tests.fake_plugins:AOHARU",
        }
    )
