"""跨游戏模块契约。

本模块**只放契约**:协议 :class:`GameModule` 与主流程消费的最小 dataclass
(:class:`Ctx`、:class:`BundleRef`、:class:`PlanEntry`、:class:`DownloadPlan`)。
具体游戏的实现放 ``games/<id>/``,由 :mod:`core.registry` 按 ``games/index.json`` 载入。

**协议范围**:只验证 ``discover / parse_catalog / classify / plan_dependencies``;
``convert / build_story / native_ui`` **不实现**,注册检查
**不得**把它们当作"契约已满足"(缺即报错,存在但未实现必须显式 ``NotImplementedError``)。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass
class Ctx:
    """采集上下文:模块 ``discover`` / ``parse_catalog`` 阶段可用的输入与出口。

    Attributes:
        cache_dir: 本地缓存根(清单与包的落点);未指定为 ``None``。
        opener: 取源用的 opener(可注入;默认实现应使用直连 opener);未指定为 ``None``。
        main_bytes: 调用方已持有的主清单字节;未取到为 ``None``。
        sound_bytes: 调用方已持有的声音清单字节;未取到为 ``None``。
    """

    cache_dir: Path | None = None
    opener: Any | None = None
    main_bytes: bytes | None = None
    sound_bytes: bytes | None = None


@dataclass
class BundleRef:
    """一个待下载(或已下载)的资源包引用。

    Attributes:
        name: 包名(如 ``<32hex>.bundle``)。
        url: 完整下载地址。
        bytes: 包字节数;下载前为 ``0``,下载后回填。
        sha256: 包内容的 SHA-256 十六进制摘要;下载前为 ``""``,下载后回填。
    """

    name: str
    url: str
    bytes: int
    sha256: str


@dataclass
class PlanEntry:
    """下载计划中的一条资源条目(字段与下载清单条目一一对应)。

    Attributes:
        key: 资源的 location key。
        kind: 统一枚举子集之一(``spine/cutin/bg/icon/ui/voice/story/other``)。
        section: 归一化(小写)段名。
        group: 资源组 id。
        role: 资源角色(texture / atlas / skel / audio / text 等)。
        tags: 附加分类标记(原分类名、未识别段名等)。
        bundle_refs: 该条目需要下载的包(``{自己的包} ∪ 依赖闭包``)。
        depends_on: 库内**条目级**依赖的 key 列表(采集一律为空)。
        closure_issues: bundle 闭包解析问题；非空时条目不可播。
    """

    key: str
    kind: str
    section: str
    group: str
    role: str
    tags: list[str]
    bundle_refs: list[BundleRef]
    depends_on: list[str]
    closure_issues: list[str]


@dataclass
class DownloadPlan:
    """一次采集的下载计划。

    Attributes:
        entries: 计划条目列表(每条自带所需包集合)。
    """

    entries: list[PlanEntry]


OPTIONAL_CALLABLES = frozenset({
    "fetch_bundle",
    "export_bundle",
    "build_collect_module",
    "build_derived",
    "build_derived_for_delete",
    "fetch_snapshot",
    "asset_version",
    "parse_catalogs",
    "plan_for_keys",
    "build_download_manifest",
    "native_ui_assets",
    "run_update_task",
    "collect_opener",
    "refresh_download_manifest",
    "import_profile",
    "import_load",
    "import_scan",
    "import_select",
    "import_derive",
    "import_local_docs",
    "import_infer_entries",
    "expand_story_selection",
    "filter_delete_artifacts",
    "filter_delete_overlay",
    "plan_delete",
    "validate_delete_selection",
    "validate_update_selection",
    "cli",
})
OPTIONAL_FLAGS = frozenset({
    "stream_bundles",
    "refresh_roles_from_classifier",
    "require_complete_source_identity",
    "require_full_initial_scope",
    "full_rebuild_on_source_change",
    "require_derived_identity",
    "unit_resource_coverage",
    "collect_module_update_task",
})
# ``asset_version`` 在 TSKX 上是版本计算方法，在 Aoharu 上是字符串版本值。
OPTIONAL_STRINGS = frozenset({"CDN", "asset_version"})
OPTIONAL_INTS = frozenset({"MANIFEST_RULES_VERSION"})

_OPTIONAL_CAPABILITY_NAMES = (
    OPTIONAL_CALLABLES | OPTIONAL_FLAGS | OPTIONAL_STRINGS | OPTIONAL_INTS
)
_MISSING_CAPABILITY = object()


def optional_capability(module: Any, name: str) -> Any | None:
    """读取已登记的可选能力；缺失或类型不符时返回 ``None``。

    未知名称直接抛 ``ValueError``，避免拼写错误退化成「能力缺失」。布尔标志的
    ``False`` 是有效值；开关判断应比较 ``is True``。注册表负责在正式加载时拒绝
    类型不符的模块，运行时访问器仍将错误类型按缺失处理，供显式注入模块 fail-closed。

    Args:
        module: 游戏模块对象。
        name: ``OPTIONAL_CALLABLES``、``OPTIONAL_FLAGS``、``OPTIONAL_STRINGS``
            或 ``OPTIONAL_INTS`` 中登记的名称。

    Returns:
        Any | None: 类型正确的能力值；能力缺失或值类型错误时为 ``None``。

    Raises:
        ValueError: 能力名称未登记。
    """
    if not isinstance(name, str) or name not in _OPTIONAL_CAPABILITY_NAMES:
        raise ValueError(f"未知的 GameModule 可选能力: {name!r}")
    value = getattr(module, name, _MISSING_CAPABILITY)
    if value is _MISSING_CAPABILITY:
        return None
    if name in OPTIONAL_CALLABLES and callable(value):
        return value
    if name in OPTIONAL_FLAGS and type(value) is bool:
        return value
    if name in OPTIONAL_STRINGS and isinstance(value, str):
        return value
    if name in OPTIONAL_INTS and isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def has_optional_capability(module: Any, name: str) -> bool:
    """判断可选能力是否存在且类型有效。

    有效的布尔能力值为 ``False`` 时仍返回 ``True``；要判断开关是否启用，应读取
    :func:`optional_capability` 的结果并比较 ``is True``。
    """
    return optional_capability(module, name) is not None


class GameModule(Protocol):
    """游戏模块必选协议与可选能力入口。

    ``discover``、``parse_catalog``、``classify``、``plan_dependencies``、``convert``、
    ``build_story``、``native_ui`` 七个方法是注册时必须提供的协议。``convert``、
    ``build_story`` 与 ``native_ui`` 可按当前游戏状态显式抛 ``NotImplementedError``。

    可选能力按值类型集中登记：

    - ``OPTIONAL_CALLABLES``：``fetch_bundle``、``export_bundle`` 缺失时使用通用
      下载器与导出器；``build_collect_module`` 缺失时直接使用注册模块；
      ``build_derived`` 缺失时不生成游戏派生文档；``fetch_snapshot``、
      ``asset_version``、``parse_catalogs``、``plan_for_keys``、
      ``build_download_manifest`` 缺失时不能用该模块刷新官方下载清单；
      ``native_ui_assets`` 缺失时没有额外原生 UI 资源。资源包导入通过
      ``import_profile``、``import_load``、``import_scan``、``import_select``、
      ``import_derive`` 与可选的 ``import_local_docs`` 分派；剧情批量选择与
      更新与删除选择校验分别由 ``expand_story_selection``、
      ``validate_update_selection``、``validate_delete_selection`` 提供；
      ``plan_delete`` 把删除请求解析为索引条目、overlay 与派生目录的过滤计划，
      ``filter_delete_artifacts`` 与 ``filter_delete_overlay`` 按计划清除派生产物；
      ``cli`` 返回插件专属的 index/collect/update handler。``asset_version``
      在 TSKX 上是可调用的版本计算器，在 Aoharu 上是字符串版本值。
    - ``OPTIONAL_FLAGS``：``stream_bundles``、``refresh_roles_from_classifier``、
      ``require_complete_source_identity``、``require_full_initial_scope``、
      ``full_rebuild_on_source_change``、``require_derived_identity``。缺失时均按
      ``False`` 处理，因此不启用流式下载、分类角色刷新或严格身份/全范围限制；
      ``collect_module_update_task`` 为 ``True`` 时，调用
      ``build_collect_module`` 会收到 ``update_task=True``。
    - ``OPTIONAL_STRINGS``：``CDN`` 缺失时由调用方回退到游戏默认值或要求显式地址；
      ``asset_version`` 字符串形态用于 Aoharu 的资源版本。
    - ``OPTIONAL_INTS``：``MANIFEST_RULES_VERSION`` 缺失时不执行规则版本匹配。

    运行时能力访问器对未知名称报 ``ValueError``；缺失或类型不符的值按缺失处理。
    正式注册时，类型不符的可选能力会报 ``TypeError``。
    """

    def discover(self, ctx: Ctx) -> dict[str, str]:
        """发现游戏当前资源版本与清单地址。

        Args:
            ctx: 采集上下文(可携带已取到的清单字节)。

        Returns:
            dict[str, str]: ``{asset_version, catalog_url}``。
        """
        ...

    def parse_catalog(self, raw: bytes) -> Any:
        """解析清单字节。

        Args:
            raw: 清单原始字节。

        Returns:
            Any: 该游戏的已解析清单对象(核心只透传)。
        """
        ...

    def classify(self, key: str) -> dict[str, Any] | None:
        """资源键分类。

        Args:
            key: Addressables 的 location key。

        Returns:
            dict | None: ``{kind, section, group, role, tags}``;``None`` 表示不采集。
        """
        ...

    def plan_dependencies(self, catalog: Any) -> DownloadPlan:
        """由清单产出下载计划(含包依赖闭包)。

        Args:
            catalog: ``parse_catalog`` 的产物。

        Returns:
            DownloadPlan: 计划条目列表。
        """
        ...

    def convert(self, bundle_ref: BundleRef, out: Path) -> list[Any]:
        """把已下载的包转换(导出)为库文件(不实现)。

        Args:
            bundle_ref: 已下载的包引用。
            out: 导出目标目录。

        Returns:
            list: 产出的库文件(``LibraryFile``)列表。
        """
        ...

    def build_story(self, script_asset: Any) -> Any:
        """把剧情脚本资产解析为 ``StoryProgram``(不实现)。

        Args:
            script_asset: 剧情脚本资产(该游戏自有形态)。

        Returns:
            Any: ``StoryProgram`` 纯数据。
        """
        ...

    def native_ui(self) -> Any:
        """产出该游戏的原生 UI 规格(``NativeUiSpec``;不实现)。

        Returns:
            Any: ``NativeUiSpec`` 纯数据。
        """
        ...
