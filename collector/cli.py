"""LioVault 采集命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import webbrowser
from collections.abc import Iterable
from pathlib import Path

from collector.pipeline import (
    Scope,
    collect,
)
from core import paths as core_paths
from core.cli_contract import CollectSetup, cli_handlers
from core.fsutil import atomic_write_json
from core.library.library_json import ensure_library
from core.library.manifest import read_manifest
from core.library.migration import apply_flat, apply_migration, plan_flat, plan_migration
from core.library.presentation import summarize_failures, user_safe_text
from core.library.prune import apply_prune, plan_prune
from core.library.uninstall import UninstallError, apply_uninstall, plan_uninstall
from core.library.verify import VerifyReport, verify_generation
from core.module import optional_capability
from core.paths import (
    apply_portable_environment,
    default_cache_dir,
    default_catalog_cache_root,
    default_gap_report_path,
    default_index_path,
    default_library_hint,
    default_library_path,
    default_report_path,
    default_vendor_root,
    resource_root,
    set_storage_root,
    storage_root,
    writable_root,
)
from core.plugins import PluginManager
from core.registry import load_game_modules
from host.first_run import prepare_storage
from host.launcher import launch
from host.settings import DEFAULT_PORT, Settings, SettingsError, load_settings
from host.single_instance import SingleInstance, activate_existing

#: ``--library`` 缺省值的说明文本:先跟随设置里的 ``libraryRoot``,未配置时才用平台默认。
_LIBRARY_HELP = (
    "库根目录;缺省跟随 settings.json 的 libraryRoot,"
    "未配置时为存储根下的 library-root"
)

#: CLI 进程内激活的插件管理器;源码态没有安装插件时为 ``None`` 等价。
_ACTIVE_PLUGINS: PluginManager | None = None


def _settings_library_path(settings: Settings) -> Path | None:
    """校验设置里的 ``libraryRoot``;未配置时返回 ``None``。

    设置文件损坏或库位置不是绝对路径时给出明确错误,不静默回退默认库:那会把
    采集写到另一座库里,而用户以为还在原位置。

    Returns:
        Path | None: 设置里的绝对路径;空串/未设置为 ``None``。

    Raises:
        SettingsError: 设置文件损坏,或 ``libraryRoot`` 不是绝对路径。

    复杂度:
        时间 O(文件大小),空间 O(1)。
    """
    configured = settings.library_root.strip()
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise SettingsError(
            f"设置里的 libraryRoot={configured!r} 不是绝对路径;"
            "请修正设置,或用 --library 显式指定库根"
        )
    return path


def _configured_library_path() -> Path | None:
    """读取并校验设置里的 ``libraryRoot``;未配置时返回 ``None``。"""
    try:
        settings = load_settings()
    except SettingsError as exc:
        raise SettingsError(
            f"无法读取设置中的库位置({exc});请修复 settings.json,"
            "或用 --library 显式指定库根"
        ) from exc
    return _settings_library_path(settings)


def _library_arg(args: argparse.Namespace, settings: Settings | None = None) -> Path:
    """解析库根:显式 ``--library`` 优先,否则跟随设置,最后才是平台默认。

    **惰性求值**是有意的:argparse 的 default 在构造解析器时求值,而
    ``default_library_path()`` 会创建目录 —— 不能让 ``dsv index`` 这类子命令
    产生建目录的副作用。显式 ``--library`` 不写设置。

    Args:
        args: 解析后的参数(可能带 ``library=None``)。

    Returns:
        Path: 库根目录。

    Raises:
        SettingsError: 设置损坏或配置的库根不是绝对路径。

    复杂度:
        时间/空间 O(1)(不含读设置文件)。
    """
    if getattr(args, "library", None) is not None:
        return args.library
    configured = (
        _settings_library_path(settings)
        if settings is not None
        else _configured_library_path()
    )
    return configured if configured is not None else default_library_path()


def _default_library_path_hint() -> Path:
    """计算默认库路径但不创建目录，供迁移 dry-run 使用。

    与 :func:`_library_arg` 同一优先级:设置里配置了库根就用它,否则返回平台
    默认位置(不创建目录)。

    Returns:
        Path: 库根目录(可能尚不存在)。

    Raises:
        SettingsError: 设置损坏或配置的库根不是绝对路径。

    复杂度:
        时间/空间 O(1)(不含读设置文件)。
    """
    configured = _configured_library_path()
    if configured is not None:
        return configured
    return default_library_hint()


def _apply_storage_root_from_settings() -> None:
    """按设置激活存储根；设置损坏时留给命令自己的错误路径处理。"""
    try:
        settings = load_settings()
    except SettingsError:
        return
    if settings.storage_root:
        set_storage_root(settings.storage_root)


def _first_run_interactive() -> bool:
    """只在冻结的 GUI 子系统双击启动时允许显示首次存储向导。"""
    return core_paths._is_frozen() and sys.stdout is None


def _plugin_manager(dev_dirs: Iterable[str | Path] = ()) -> PluginManager:
    """构造命令行侧插件管理器，激活可写目录里的已安装插件。

    Args:
        dev_dirs: 未打包的开发插件仓根目录；与 ``serve --plugin-dir`` 相同，
            开发目录优先于内置与已安装版本。

    Returns:
        PluginManager: 已扫描并激活的插件管理器。

    复杂度:
        时间 O(插件数 × 文件数)，空间 O(插件数)。
    """
    return PluginManager(
        resource_root() / "games",
        installed_root=writable_root() / "plugins",
        dev_roots=dev_dirs,
        viewer_root=resource_root() / "viewer",
    )


def _parser() -> argparse.ArgumentParser:
    """构造 CLI 参数解析器。

    Returns:
        argparse.ArgumentParser: 支持 index/collect/verify/serve/export 的解析器。

    复杂度:
        时间/空间 O(参数声明数)。
    """
    parser = argparse.ArgumentParser(prog="dsv")
    sub = parser.add_subparsers(dest="command", required=True)
    index = sub.add_parser("index")
    index.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    index.add_argument(
        "--plugin-dir",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="加载未打包的插件源码目录，可重复；仅开发用，优先于内置与已安装版本",
    )
    index.add_argument("--cdn", default=None, help="CDN 根地址;DOTABYSS 官方模式下覆盖默认地址")
    index.add_argument(
        "--offline-snapshot", action="store_true",
        help="DOTABYSS 只使用本机缓存生成清单;不访问网络",
    )
    index.add_argument(
        "--official", action="store_true",
        help="DOTABYSS 从官方 CDN 取包(默认);与本机 catalog 组合生成清单",
    )
    index.add_argument("--catalog", type=Path, default=None, help="显式 Addressables .bin 快照")
    index.add_argument("--catalog-dir", type=Path, default=None, help="Addressables catalog 缓存目录")
    index.add_argument("--bundle-cache-dir", type=Path, default=None, help="DOTABYSS 本机 Caches 根目录")
    index.add_argument("--download-cache-dir", type=Path, default=None, help="DOTABYSS 本机 DownloadCache 目录")
    index.add_argument(
        "--cache", type=Path, default=None,
        help="清单/导出缓存根;缺省为 data/cache/<game>。TSKX 拉清单落在 <cache>/catalog/,DOTABYSS 导出缓存在 <cache>/client/",
    )
    index.add_argument(
        "--index", type=Path, default=None,
        help="下载清单路径;缺省为 data/index/<game>/<game>.download.json",
    )
    index.add_argument(
        "--refresh", action="store_true",
        help="绕过清单缓存直拉官方重建下载清单(官方更新后用)",
    )
    index.add_argument(
        "--check", action="store_true",
        help="只对比官方版本与本地清单,不写盘;退出码 0=最新 1=有更新/无本地清单",
    )
    collect_parser = sub.add_parser("collect")
    collect_parser.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    collect_parser.add_argument(
        "--plugin-dir",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="加载未打包的插件源码目录，可重复；仅开发用，优先于内置与已安装版本",
    )
    collect_parser.add_argument("--cdn", default=None, help="CDN 根地址;DOTABYSS 官方模式下覆盖默认地址")
    collect_parser.add_argument(
        "--offline-snapshot", action="store_true",
        help="DOTABYSS 只从本机缓存采集;未指定范围时默认全量,不访问网络",
    )
    collect_parser.add_argument(
        "--official", action="store_true",
        help="DOTABYSS 从官方 CDN 采集(默认);本机缓存作为加速",
    )
    collect_parser.add_argument("--catalog", type=Path, default=None, help="显式 Addressables .bin 快照")
    collect_parser.add_argument("--catalog-dir", type=Path, default=None, help="Addressables catalog 缓存目录")
    collect_parser.add_argument("--bundle-cache-dir", type=Path, default=None, help="DOTABYSS 本机 Caches 根目录")
    collect_parser.add_argument("--download-cache-dir", type=Path, default=None, help="DOTABYSS 本机 DownloadCache 目录")
    collect_parser.add_argument(
        "--cache", type=Path, default=None,
        help="bundle 缓存目录;缺省为 data/cache/<game>/bundle,文件为 <cache>/<name>.bundle",
    )
    collect_parser.add_argument(
        "--index", type=Path, default=None,
        help="下载清单路径;缺省为 data/index/<game>/<game>.download.json",
    )
    collect_parser.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    collect_parser.add_argument(
        "--report", type=Path, default=None,
        help="覆盖报告路径;缺省为 data/reports/<game>/coverage.json",
    )
    collect_parser.add_argument(
        "--keep", type=int, default=3,
        help="采集成功后保留的旧索引个数(不含当前索引);0 = 关闭自动清理",
    )
    collect_parser.add_argument(
        "--workers", type=int, default=1,
        help="下载并发数;1 = 串行(缺省)。同名包只取一次,并发不改变采集结果",
    )
    collect_parser.add_argument("--group", dest="groups", action="append", nargs="+", default=[])
    collect_parser.add_argument("--section", dest="sections", action="append", nargs="+", default=[])
    collect_parser.add_argument(
        "--kind", dest="kinds", action="append", nargs="+", default=[],
        help="按 kind 收窄，可与 --section/--group 组合",
    )
    collect_parser.add_argument(
        "--prefix", dest="prefixes", action="append", nargs="+", default=[],
        help="按键前缀取回，可多次；之间取并集，再与 --group/--section/--kind 取交集",
    )
    collect_parser.add_argument(
        "--limit", type=int, default=None,
        help="每个 section 最多保留的条目数;常规默认 1,DOTABYSS 默认 0(不限);负值 = 空范围",
    )
    collect_parser.add_argument("--quality", default=None)
    collect_parser.add_argument("--layer", default=None)
    collect_parser.add_argument("--allow-version-change", action="store_true")
    collect_parser.add_argument(
        "--force", action="store_true",
        help="忽略旧代际复用，重新下载并导出本次范围内的条目（导出器修复后重导用）",
    )
    verify = sub.add_parser("verify")
    verify.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    verify.add_argument(
        "--plugin-dir",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="加载未打包的插件源码目录，可重复；仅开发用，优先于内置与已安装版本",
    )
    verify.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    verify.add_argument("--full", action="store_true", help="逐字节核对资源 SHA-256")
    prune = sub.add_parser("prune", help="回收旧索引与未被引用的资产:默认只打印计划,--apply 才删除")
    prune.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    prune.add_argument(
        "--plugin-dir",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="加载未打包的插件源码目录，可重复；仅开发用，优先于内置与已安装版本",
    )
    prune.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    prune.add_argument(
        "--keep", type=int, default=3,
        help="保留的旧索引个数(不含当前索引);0 = 只保留当前索引",
    )
    prune.add_argument("--apply", action="store_true", help="真正删除;缺省只打印计划(dry-run)")
    uninstall = sub.add_parser(
        "uninstall",
        help="卸载一个游戏的库产物(活树、旧布局目录、清单条目):不带 --yes 一律不删",
    )
    uninstall.add_argument(
        "--game", required=True, help="要卸载的游戏 id(必填:危险操作不设默认值)",
    )
    uninstall.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    uninstall.add_argument(
        "--yes", action="store_true", help="确认执行;缺省只打印将删除的内容并以 2 退出",
    )
    migrate = sub.add_parser(
        "migrate-library",
        help="迁移旧库派生数据布局;默认只打印计划,--apply 才修改磁盘",
    )
    migrate.add_argument("--library-root", type=Path, default=None, help="资源库根目录")
    migrate.add_argument("--to-flat", action="store_true", help="把激活旧代际迁移为单棵活树")
    migrate.add_argument("--game", help="迁移的游戏 ID（--to-flat 时必填）")
    migrate.add_argument("--apply", action="store_true", help="执行迁移;缺省只运行 dry-run")
    migrate.add_argument(
        "--no-verify", action="store_true", help="跳过全量 SHA-256 校验并保留全部旧目录"
    )
    gaps = sub.add_parser(
        "gaps",
        help="生成缺口归因报告:把每条缺口按原因分类(源站没有/规则漏采/下载失败/…),写到独立文件",
    )
    gaps.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    gaps.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    gaps.add_argument(
        "--cache", type=Path, default=None,
        help="bundle 缓存目录;缺省为 data/cache/<game>/bundle(归因要看包在不在)",
    )
    gaps.add_argument(
        "--index", type=Path, default=None,
        help="显式指定代际索引;缺省按 manifest.json 取激活代际",
    )
    gaps.add_argument(
        "--deep", action="store_true",
        help="深挖到字节层:真从包里取数据,把「对象在但取不到」与「取得到却没落地」分开;慢得多",
    )
    gaps.add_argument(
        "--compare", type=Path, default=None,
        help="与上一份报告对比,打印各归因的增减(修复前后缺口数对比)",
    )
    gaps.add_argument(
        "--out", type=Path, default=None,
        help="报告路径;缺省为 data/reports/<game>/gap-attribution.json",
    )
    gaps.add_argument(
        "--samples", type=int, default=20,
        help="每类归因保留的样例条数(只影响报告体积,不影响计数)",
    )
    plugin = sub.add_parser(
        "plugin",
        help="查看、安装或移除游戏插件包;安装包必须带官方签名",
    )
    plugin.add_argument("action", choices=("list", "install", "remove"))
    plugin.add_argument("target", nargs="?", help="install 的 zip 路径,或 remove 的插件 id")
    plugin.add_argument("--force", action="store_true", help="允许覆盖同版本或降级")
    update = sub.add_parser(
        "update",
        help="按插件的更新实现生成官方更新清单",
    )
    update.add_argument("--game", required=True, help="游戏 id;主程序不再内置游戏")
    update.add_argument(
        "--appv", default=None,
        help="Aoharu 目标资源版本;缺省自动探测官方最新 appv",
    )
    update.add_argument("--cdn", default=None, help="覆盖 TSKX 官方 CDN 根地址")
    update.add_argument(
        "--cache", type=Path, default=None,
        help="catalog 缓存根;缺省为 data/cache/<game>",
    )
    update.add_argument(
        "--index", type=Path, default=None,
        help="官方下载清单路径;缺省为 data/index/<game>/<game>.download.json",
    )
    update.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    update.add_argument(
        "--out", type=Path, default=None,
        help="更新清单路径;缺省为 data/reports/<game>/update-manifest.json",
    )
    update.add_argument("--book", type=Path, default=None, help="book.json 路径;缺省取当前代际 derived/book.json")
    update.add_argument("--titles", type=Path, default=None, help="可选的人工称号表;缺省读取已安装或开发 TSKX 插件包内的 unit-titles.json(存在时)")
    update.add_argument(
        "--reuse-from", type=Path, default=None,
        help="Aoharu 复用来源取回目录;缺省为 data/cache/aoharu/library-<当前 appv>",
    )
    update.add_argument(
        "--prune-old", action="store_true",
        help="Aoharu 建库成功后删除同目录下其它 library-appv* 旧缓存",
    )
    update.add_argument(
        "--refresh", action="store_true",
        help="先绕过 catalog 缓存直拉官方重建下载清单,再生成更新清单(TSKX)",
    )
    update.add_argument(
        "--check", action="store_true",
        help="只比较版本,不下载、不建库;退出码 0=最新 1=有更新 2=无法判定",
    )
    update.add_argument(
        "--download", choices=("none", "basic", "full", "all", "changed"), default=None,
        help="更新范围由插件解释:none 只生成清单,basic/full/all 为资源档位,changed 只取变化项",
    )
    update.add_argument(
        "--unit", dest="units", action="append", type=int, default=[],
        help="只下载这些单位号;可多次。更新清单仍覆盖全部单位",
    )
    update.add_argument(
        "--workers", type=int, default=None,
        help="下载并发数;缺省由插件决定",
    )
    update.add_argument(
        "--keep", type=int, default=None,
        help="采集成功后保留的旧索引个数(不含当前索引);0 = 关闭自动清理",
    )
    serve = sub.add_parser("serve")
    serve.add_argument("--library", type=Path, default=None, help=_LIBRARY_HELP)
    serve.add_argument(
        "--storage", type=Path, default=None,
        help="存储根;缺省用 settings.json 的 storageRoot,首次启动会询问;设置后库根默认改到其下 library-root",
    )
    serve.add_argument(
        "--port", type=int, default=None,
        help="只读服务监听端口;缺省用设置文件的端口(默认 10721),0 = 系统分配",
    )
    serve.add_argument(
        "--no-browser", action="store_true", help="不自动打开浏览器"
    )
    serve.add_argument(
        "--no-tray", action="store_true",
        help="不挂托盘(无桌面会话/远程场景);此时 Ctrl+C 退出",
    )
    serve.add_argument(
        "--plugin-dir",
        action="append",
        type=Path,
        default=[],
        metavar="DIR",
        help="加载未打包的插件源码目录，可重复；仅开发用，优先于内置与已安装版本",
    )
    return parser


def _module(game: str):
    """从仓库资源目录载入游戏模块。

    Args:
        game: 游戏 id。

    Returns:
        object: 注册的游戏模块。

    Raises:
        KeyError: 游戏未注册。

    复杂度:
        时间 O(游戏数 × 方法数)，空间 O(游戏数)。
    """
    modules = load_game_modules(resource_root() / "games", plugins=_ACTIVE_PLUGINS)
    try:
        return modules[game]
    except KeyError as exc:
        raise KeyError(f"未注册游戏: {game}") from exc


def _plugin(args: argparse.Namespace) -> int:
    """执行插件查看、安装或移除子命令。

    Args:
        args: 含 ``action``、``target`` 与 ``force`` 的命名空间。

    Returns:
        int: 进程退出码。

    复杂度:
        时间由动作决定；安装为 O(包总字节数 + 插件文件数)。
    """
    from host.plugin_install import PluginInstallError, install_plugin_package, remove_plugin

    root = writable_root() / "plugins"
    action = args.action
    if action == "list":
        manager = _ACTIVE_PLUGINS if _ACTIVE_PLUGINS is not None else _plugin_manager()
        for plugin in manager.plugins():
            source = "内置" if plugin.bundled else "已安装"
            print(f"{plugin.id}\t{plugin.version}\t{source}")
        for error in manager.errors:
            print(f"[警告] {error}", file=sys.stderr)
        return 0
    if not args.target:
        print("plugin install/remove 需要目标路径或插件 id", file=sys.stderr)
        return 2
    try:
        if action == "install":
            result = install_plugin_package(
                args.target,
                root,
                force=bool(args.force),
            )
            print(
                f"已安装 {result['id']} {result['version']} → {result['path']};"
                "重启服务后生效"
            )
            return 0
        result = remove_plugin(args.target, root)
        print(f"已移除 {result['id']}: {result['path']};重启服务后生效")
        return 0
    except PluginInstallError as exc:
        print(f"插件操作失败: {exc}", file=sys.stderr)
        return 1


def _default_cdn(game: str, module) -> str:
    """取得游戏模块的 CDN 默认值。

    Args:
        game: 游戏 id。
        module: 注册表返回的游戏模块对象。

    Returns:
        str: 模块显式提供的 CDN。

    Raises:
        ValueError: 游戏模块没有可用的 CDN 默认值。

    复杂度:
        时间/空间 O(1)。
    """
    configured = optional_capability(module, "CDN")
    if configured:
        return str(configured)
    raise ValueError(f"游戏 {game!r} 未提供 CDN，请显式传入 --cdn")


def _resolve_data_paths(args: argparse.Namespace, *, catalog_root: bool) -> None:
    """按 ``--game`` 补齐缺省的缓存、清单与报告路径。

    argparse 的 ``default`` 在构造解析器时求值,那时还读不到 ``--game``,所以这些
    参数先留 ``None``,解析完再补默认值。只算路径,不建目录。

    Args:
        args: 解析后的参数;函数就地写入 ``cache``、``index`` 与 ``report``
            (该子命令有这几个参数时)。
        catalog_root: ``True`` 时 ``cache`` 取清单缓存根(``index`` 子命令),
            否则取 bundle 缓存目录(``collect`` 子命令)。

    Returns:
        None.

    复杂度:
        时间/空间 O(1)。
    """
    if args.cache is None:
        args.cache = (
            default_catalog_cache_root(args.game) if catalog_root
            else default_cache_dir(args.game)
        )
    if args.index is None:
        args.index = default_index_path(args.game)
    if hasattr(args, "report") and args.report is None:
        args.report = default_report_path(args.game)


def _index(args: argparse.Namespace) -> int:
    """执行 index 子命令，读取来源并写出下载清单。

    DOTABYSS 的清单由本机 catalog 生成，不访问网络；其它游戏仍按 CDN 取快照。

    Args:
        args: 解析后的 index 参数。

    Returns:
        int: 成功为 0，失败为非零。

    复杂度:
        时间 O(清单解析与分类规模)，空间 O(清单规模)。
    """
    _resolve_data_paths(args, catalog_root=True)
    if args.offline_snapshot or args.official:
        module = _module(args.game)
        handlers = cli_handlers(module)
        if handlers is None or handlers.index is None:
            raise ValueError("当前游戏不支持 --offline-snapshot/--official")
        return handlers.index(args, module, _library_arg(args))
    module = _module(args.game)
    handlers = cli_handlers(module)
    if handlers is not None and handlers.index is not None:
        return handlers.index(args, module, _library_arg(args))

    from collector.fetch import no_proxy_opener

    # --refresh/--check 都绕过 catalog 缓存直拉官方(否则缓存永远命中,
    # 官方更新既看不到也刷不进来);--check 只对比不落盘。
    refresh = args.refresh or args.check
    snapshot = module.fetch_snapshot(
        args.cdn or _default_cdn(args.game, module), args.cache, no_proxy_opener(),
        refresh=refresh,
    )
    official_version = module.asset_version(snapshot["main_bytes"], snapshot["sound_bytes"])
    old_version = ""
    if args.index.is_file():
        try:
            old_version = str(json.loads(args.index.read_text(encoding="utf-8")).get("source_asset_version") or "")
        except (OSError, ValueError):
            old_version = ""

    if args.check:
        if not old_version:
            print(f"本地清单不存在;官方版本 {official_version[:16]}…")
            return 1
        if old_version == official_version:
            print(f"已是最新:{official_version[:16]}…")
            return 0
        print(f"官方有更新:本地 {old_version[:16]}… → 官方 {official_version[:16]}…")
        return 1

    catalog = module.parse_catalogs(snapshot["main_bytes"], snapshot["sound_bytes"])
    keys = [value for _, kind, value in catalog.keys if kind == "str"]
    plan = module.plan_for_keys(catalog, keys)
    doc = module.build_download_manifest(snapshot, plan, getattr(plan, "skipped", 0))
    args.index.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.index, doc)
    if old_version and old_version != official_version:
        print(f"清单已更新:本地 {old_version[:16]}… → 官方 {official_version[:16]}…")
    print(args.index)
    return 0


def _collect(args: argparse.Namespace) -> int:
    """执行 collect 子命令并打印激活代际。

    Args:
        args: 解析后的 collect 参数。

    Returns:
        int: 成功为 0，失败为非零。

    复杂度:
        与 :func:`collector.pipeline.collect` 相同。
    """
    _resolve_data_paths(args, catalog_root=False)
    if args.offline_snapshot or args.official:
        module = _module(args.game)
        handlers = cli_handlers(module)
        if handlers is None or handlers.collect is None:
            raise ValueError("当前游戏不支持 --offline-snapshot/--official")
    else:
        module = _module(args.game)
        handlers = cli_handlers(module)
    collector_opener = None
    if handlers is not None and handlers.collect is not None:
        setup = handlers.collect(args, module, _library_arg(args))
        if not isinstance(setup, CollectSetup):
            raise TypeError("游戏模块的 cli.collect 返回值必须是 CollectSetup")
        module = setup.module
        cache_dir = setup.cache_dir
        cdn = setup.cdn
        collector_opener = setup.opener
        limit = setup.limit
        quality = setup.quality
        layer = setup.layer
    else:
        cache_dir = args.cache
        cdn = args.cdn or _default_cdn(args.game, module)
        limit = args.limit if args.limit is not None else 1
        quality = args.quality if args.quality is not None else "HighQuality"
        layer = args.layer if args.layer is not None else "general"
        # 有装配钩子的插件要拿到本次清单与缓存目录,否则派生阶段(章节编译、
        # 角色名表)拿不到包,库只会留下 seed 的基础资料。
        builder = optional_capability(module, "build_collect_module")
        if callable(builder):
            bound = builder(
                index_path=args.index or default_index_path(args.game),
                cache_dir=cache_dir or default_cache_dir(args.game),
                cdn=cdn,
            )
            if bound is not None:
                module = bound
    groups = [value for values in args.groups for value in values]
    sections = [value for values in args.sections for value in values]
    kinds = [value for values in args.kinds for value in values]
    prefixes = [value for values in args.prefixes for value in values]
    library_root = _library_arg(args)
    ensure_library(library_root)  # 旧库首次打开补写 library.json
    scope = Scope(
        groups=groups,
        sections=sections,
        limit=limit,
        quality=quality,
        layer=layer,
        kinds=kinds,
        prefixes=tuple(prefixes),
    )
    kwargs = {
        "allow_version_change": args.allow_version_change,
        "report_path": args.report,
        "prune_keep": args.keep,
        "download_workers": args.workers,
        "force_export": args.force,
        "module": module,
    }
    if collector_opener is not None:
        kwargs["opener"] = collector_opener
    collect(
        library_root, args.game, scope, cdn, cache_dir, args.index, **kwargs,
    )
    print("采集完成。")
    return 0


def _verify(args: argparse.Namespace) -> int:
    """执行 verify 子命令检查当前激活代际。

    Args:
        args: 解析后的 verify 参数。

    Returns:
        int: 全部通过为 0，缺失或校验失败为非零。

    复杂度:
        默认快速口径时间 O(index 大小 + 文件数); ``--full`` 还需读取文件总字节数。
    """
    library_root = _library_arg(args)
    ensure_library(library_root)  # 旧库首次打开补写 library.json
    current = read_manifest(library_root)
    item = next((entry for entry in current.games if entry.id == args.game), None) if current else None
    if item is None:
        print("未找到当前代际", file=sys.stderr)
        return 1
    report = verify_generation(library_root, args.game, item.generation, full=args.full)
    if report.ok:
        print("全部通过")
        return 0
    print(
        user_safe_text("校验失败: " + summarize_failures(report.failures)),
        file=sys.stderr,
    )
    return 1


def _prune(args: argparse.Namespace) -> int:
    """执行 prune 子命令:打印(默认)或执行(--apply)旧代际清理计划。

    Args:
        args: 解析后的 prune 参数(``game`` / ``library`` / ``keep`` / ``apply``)。

    Returns:
        int: 成功为 0(激活代际读不出也按"不删"成功返回,计划里会写明)。

    复杂度:
        时间 O(代际数 + 待删代际的文件数),空间 O(代际数)。
    """
    library_root = _library_arg(args)
    ensure_library(library_root)
    plan = plan_prune(library_root, args.game, keep=args.keep)
    freed = plan.freed_bytes / (1024 * 1024 * 1024)
    if not plan.remove and not plan.remove_derived:
        print(f"没有需要清理的旧资料(保留个数 {plan.keep})")
        return 0
    verb = "已删除" if args.apply else "待删除(dry-run,加 --apply 执行)"
    print(f"{verb}: {len(plan.remove)} 个旧版本,约 {freed:.2f} GB")
    if plan.remove_derived:
        print(f"派生资料同时清理 {len(plan.remove_derived)} 个目录。")
    if args.apply:
        removed = apply_prune(library_root, plan)
        # 派生目录的删除结果不回传(与代际本体解耦),这里只报计划条数。
        print(
            f"完成:删除 {len(removed)} 个旧版本;"
            f"派生目录 {len(plan.remove_derived)} 个按计划一并清理"
        )
    return 0


def _uninstall(args: argparse.Namespace) -> int:
    """执行 uninstall 子命令:打印计划,``--yes`` 才真正卸载。

    卸载不可撤销,所以**默认拒绝**:不带 ``--yes`` 时只把将删的东西摊开并返回
    非零(``2`` = 已给出计划但未执行),不因为"敲了命令"就当成确认。

    Args:
        args: 解析后的 uninstall 参数(``game`` / ``library`` / ``yes``)。

    Returns:
        int: ``0`` 已卸载;``2`` 只打印了计划(缺 ``--yes``);``1`` 拒绝或失败
        (未安装、库没有清单、清单写入失败)。

    复杂度:
        时间 O(待删目录的文件数 + 目录数),空间 O(目录数)。
    """
    library_root = _library_arg(args)
    if not Path(library_root).is_dir():
        print("库目录不存在。", file=sys.stderr)
        return 1
    try:
        plan = plan_uninstall(library_root, args.game)
    except UninstallError as exc:
        print(user_safe_text(str(exc)), file=sys.stderr)
        return 1

    freed = plan.freed_bytes / (1024 * 1024)
    # 卸载的目标常常只有几百 MB,统一按 GB 会一律显示 0.00,失去参考价值。
    freed_text = f"{freed / 1024:.2f} GB" if freed >= 1024 else f"{freed:.1f} MB"
    print(
        f"游戏 {plan.game}:"
        f"待删除 {len(plan.directories)} 个目录,约 {freed_text}"
    )
    print("同时移除该游戏的安装记录。")
    if not args.yes:
        print("未删除任何内容:卸载不可撤销,确认无误后加 --yes 重跑。", file=sys.stderr)
        return 2

    try:
        removed = apply_uninstall(library_root, plan)
    except OSError as exc:
        # 摘指针失败时目录一个都没动,库还是原样。
        print(user_safe_text(f"清单写入失败({exc});目录未删除,库保持原样。"), file=sys.stderr)
        return 1
    # 残留按"执行后是否还在"判定:被占用的文件会让 rmtree 半途而废。
    failed = [relative for relative in plan.directories if (Path(library_root) / relative).exists()]
    if failed:
        print(
            f"有 {len(failed)} 个目录未能删除(通常是文件被占用);可重试卸载或运行清理。",
            file=sys.stderr,
        )
    print(f"完成:已删除 {len(removed)} 个目录,清单条目已摘除")
    return 0


def _migrate_library(args: argparse.Namespace) -> int:
    """打印迁移计划，只有显式传入 ``--apply`` 才移动目录。"""
    if getattr(args, "to_flat", False):
        if args.game is None:
            raise ValueError("--to-flat 必须显式指定 --game")
        game = args.game
        library_root = args.library_root or _default_library_path_hint()
        plan = plan_flat(library_root, game)
        if not args.apply:
            if not plan.files and not plan.deletes:
                print(f"游戏 {plan.game} 已是单棵活树布局，没有待迁移文件或旧目录。")
                return 0
            verify_note = "跳过全量校验，执行时保留旧目录" if args.no_verify else "全量校验通过后才删除旧目录"
            print(
                f"dry-run:单棵活树迁移游戏 {plan.game} {plan.generation}，"
                f"待落位 {plan.files} 个文件（硬链接 {len(plan.links)} 个），"
                f"共 {plan.bytes} 字节；待删目录 {len(plan.deletes)} 个；"
                f"{verify_note}。未修改资源库。"
            )
            for directory in plan.deletes:
                print(f"  待删: {directory.relative_to(plan.library_root).as_posix()}")
            return 0

        result = apply_flat(
            library_root, plan, verify_full=not args.no_verify
        )
        deleted = result.deleted or []
        print(
            f"单棵活树迁移完成:实际落位 {result.files} 个文件，"
            f"共 {result.bytes} 字节；删除旧目录 {len(deleted)} 个。"
        )
        if args.no_verify:
            print("已跳过全量校验，旧目录全部保留。")
        return 0

    if args.game is not None or args.no_verify:
        raise ValueError("--game 与 --no-verify 仅适用于 --to-flat")

    if args.library_root is None:
        raise ValueError("旧派生目录迁移必须指定 --library-root")
    migration_plan = plan_migration(args.library_root)
    if not migration_plan.moves:
        print("没有需要迁移的派生资料。")
        return 0
    if not args.apply:
        print(
            f"dry-run:发现 {len(migration_plan.moves)} 个目录、"
            f"{migration_plan.files_to_move} 个文件，"
            f"共 {migration_plan.bytes_to_move} 字节；未修改资源库。"
        )
        return 0
    moved = apply_migration(args.library_root, migration_plan)
    print(
        f"已迁移 {moved} 个派生目录、{migration_plan.files_to_move} 个文件，"
        f"共 {migration_plan.bytes_to_move} 字节。"
    )
    return 0


def _gaps(args: argparse.Namespace) -> int:
    """执行 gaps 子命令:生成缺口归因报告并打印汇总。

    归因要看「包在不在缓存里」,所以要一并接 ``--cache``;包读取器默认用
    ``collector.unity.read_bundle``(依赖 UnityPy),只在真跑时才导入 —— 报告本身
    的逻辑在 ``core.library.gaps``,不依赖第三方库。

    Args:
        args: 解析后的 gaps 参数(``game`` / ``library`` / ``cache`` / ``index`` /
            ``deep`` / ``compare`` / ``out`` / ``samples``)。

    Returns:
        int: 成功为 0(缺口数为 0 也算成功);库/索引/缓存读不出为 1。

    复杂度:
        时间 O(缺口数 + 扫描包大小合计),空间 O(包对象表 + 缺口数)。
    """
    from collector.unity import read_bundle  # 延迟导入:UnityPy 只有扫包时才需要
    from core.library.gaps import GapReportError, build_gap_report, compare_reports

    library_root = _library_arg(args)
    ensure_library(library_root)
    cache = args.cache if args.cache is not None else default_cache_dir(args.game)

    # 进度只打到 stderr 且仅在终端里:重定向到文件时不该塞进一堆 \r。
    progress = sys.stderr.isatty()

    def _on_progress(done: int, total: int) -> None:
        if progress and (done % 50 == 0 or done == total):
            print(f"\r扫包 {done}/{total}", end="", file=sys.stderr, flush=True)

    try:
        report = build_gap_report(
            library_root,
            args.game,
            bundle_dir=cache,
            reader=read_bundle,
            index_path=args.index,
            deep=args.deep,
            sample_limit=max(0, args.samples),
            on_progress=_on_progress,
        )
    except GapReportError as exc:
        print(user_safe_text(str(exc)), file=sys.stderr)
        return 1
    finally:
        if progress:
            print("", file=sys.stderr)  # 收掉进度行,别和后面的汇总粘在一起

    totals = report["totals"]
    entries = totals["entries"]
    share = (totals["gaps"] / entries * 100) if entries else 0.0
    print(
        f"游戏 {args.game} · {'深挖' if report['mode'] == 'deep' else '浅层'}"
    )
    print(
        f"条目 {entries},完整 {totals['complete']},缺口 {totals['gaps']}({share:.1f}%)"
        f";扫包 {totals['packages']} 个,不可读 {totals['packagesUnreadable']} 个"
    )
    if not totals["reasons"]:
        print("没有缺口,无需归因。")
    else:
        print("归因分布:")
        for reason, count in sorted(totals["reasons"].items(), key=lambda kv: -kv[1]):
            row = report["reasons"][reason]
            kinds = " / ".join(
                f"{kind} {num}"
                for kind, num in sorted(row["kinds"].items(), key=lambda kv: -kv[1])[:5]
            )
            print(f"  {reason:<17}{row['label']:<8}{count:>7}  {row['share'] * 100:>5.1f}%  {kinds}")

    out = args.out if args.out is not None else default_gap_report_path(args.game)
    baseline: dict | None = None
    compare_error = ""
    # 基线**先读后写**:``--compare`` 通常就指向上次那份同名报告(每天跑一次的用法),
    # 先写会把基线覆盖成本次结果,增减永远为 0。
    if args.compare is not None:
        try:
            baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        except OSError as exc:
            compare_error = f"对比基线读不出({type(exc).__name__})"
        except ValueError:
            compare_error = f"对比基线不是合法 JSON: {args.compare}"

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"报告: {out}")

    # 对比失败也要先把报告写下去:报告是主产物,而它已经花掉了一整轮扫包。
    if compare_error:
        print(compare_error, file=sys.stderr)
        return 1
    if baseline is not None:
        try:
            diff = compare_reports(report, baseline)
        except GapReportError as exc:
            print(user_safe_text(str(exc)), file=sys.stderr)
            return 1
        base = diff["baseline"]
        print(
            f"对比 {base.get('generatedAt') or '?'}"
            f" ({base.get('mode') or '?'}):"
        )
        for reason, row in diff["delta"].items():
            print(
                f"  {reason:<17}{row['label']:<8}"
                f"{row['before']:>7} → {row['after']:<7}{row['change']:+d}"
            )
        print(f"  合计{'':<19}{diff['totalChange']:+d}")
    return 0


def _update(args: argparse.Namespace) -> int:
    """执行 update 子命令；具体维护流程由插件提供。

    Args:
        args: 解析后的 update 参数。

    Returns:
        int: 成功为 0，失败为非零。

    复杂度:
        由插件维护流程决定。
    """
    module = _module(args.game)
    handlers = cli_handlers(module)
    if handlers is not None and handlers.update is not None:
        return handlers.update(args, module, _library_arg(args))
    raise ValueError(
        f"游戏 {args.game!r} 未提供 update 维护流程；"
        "请使用对应插件仓内的维护工具"
    )


#: 无托盘模式下的退出信号。程序更新安装前由服务线程置位,主线程才能收起服务。
_SHUTDOWN_EVENT = threading.Event()


def _wait_forever() -> None:
    """阻塞当前线程直到被中断(只读服务在后台线程运行,主线程在此等待)。

    独立成函数是为了让「无参数入口」的接线用例能替换掉真等待(见
    ``tests/host/test_cli_entry.py``)。

    Returns:
        None

    复杂度:
        时间 O(1)(等待期间不占 CPU),空间 O(1)。
    """
    _SHUTDOWN_EVENT.wait()


def _verify_fn(library_root: Path):
    """构造向导的校验函数:校验该游戏**当前激活代际**。

    与 ``dsv verify`` 同一口径;没有该游戏的代际时返回一份带 ``failures`` 的报告
    (fail-closed,不假装通过)。

    Args:
        library_root: 库根目录。

    Returns:
        Callable[[str], VerifyReport]: ``verify(game) -> 报告``。

    复杂度:
        时间 O(index 大小 + 文件字节数),空间 O(单文件大小)。
    """

    def verify(game: str) -> VerifyReport:
        """校验 ``game`` 的当前激活代际。

        Args:
            game: 游戏 id。

        Returns:
            VerifyReport: 四字段报告。
        """
        current = read_manifest(library_root)
        item = (
            next((entry for entry in current.games if entry.id == game), None)
            if current is not None
            else None
        )
        if item is None:
            return VerifyReport(
                ok=False, checked=0, failures=[f"未找到当前代际: {game}"], warnings=[]
            )
        return verify_generation(library_root, game, item.generation)

    return verify


def _serve(args: argparse.Namespace) -> int:
    """启动单进程观看服务,Windows 下挂托盘常驻,其余平台前台阻塞。

    Args:
        args: 解析后的 serve 参数(``library`` / ``storage`` / ``port`` /
            ``no_browser`` / ``no_tray`` / ``plugin_dir``)。

    Returns:
        int: 正常退出(托盘退出/键盘中断)为 0。

    Raises:
        OSError: 端口绑定失败(由 :func:`main` 转非零退出码)。

    复杂度:
        时间/空间由请求量决定。
    """
    instance = SingleInstance()
    if not instance.acquire():
        try:
            settings_port = load_settings().port
        except (OSError, SettingsError, ValueError):
            # 第二实例在设置损坏时仍按默认端口尝试唤起。
            settings_port = DEFAULT_PORT
        ports = []
        for candidate in (args.port, settings_port):
            if candidate is not None and candidate not in ports:
                ports.append(candidate)
        if activate_existing(ports):
            print("已在运行,已打开主页", flush=True)
            return 0
        print("已有实例正在运行,无法打开主页", file=sys.stderr, flush=True)
        return 1

    launcher = None
    tray = None
    _SHUTDOWN_EVENT.clear()
    try:
        settings = load_settings()
        if args.storage is not None:
            prepared = prepare_storage(
                settings,
                storage=args.storage,
                pin_library=args.library is None,
            )
            if prepared is None:
                raise RuntimeError("显式存储根准备失败")
            settings = prepared
        elif (
            args.library is None
            and not settings.storage_root
            and storage_root() is None
            and _first_run_interactive()
        ):
            prepared = prepare_storage(settings, interactive=True)
            if prepared is None:
                print("未选择存储位置,已退出", file=sys.stderr)
                return 0
            settings = prepared
        if settings.storage_root:
            set_storage_root(settings.storage_root)
        global _ACTIVE_PLUGINS
        _ACTIVE_PLUGINS = _plugin_manager()
        library_root = _library_arg(args, settings)
        ensure_library(library_root)  # 服务自身只读;补写发生在启动前
        # 主页统计要扫全库文件(inode 去重),冷启动要几十秒。先起预热线程再打开
        # 浏览器,让首个 /stats.json 尽量命中缓存,而不是和浏览器请求同时解析。
        import threading

        from host.stats import prewarm

        threading.Thread(
            target=prewarm, args=(library_root,), name="stats-prewarm", daemon=True
        ).start()
        launcher = launch(
            library_root,
            resource_root() / "viewer",
            resource_root() / "games",
            vendor_root=default_vendor_root(),
            readonly_port=args.port,
            open_browser=not args.no_browser,
            dev_plugin_dirs=args.plugin_dir,
        )
        # 回调挂在 Launcher 上而不是某个 host 实例上:存储位置迁移/接管会重建
        # host,旧 host 上的回调不会丢。
        # 唤起已有实例时回到主页，不再打开局域网/控制面板页；控制面板仍在
        # 设置「连接」和 /panel 保留入口。
        launcher.activate_fn = lambda: webbrowser.open(launcher.url)

        def request_shutdown() -> None:
            """程序更新安装前退出服务,把文件锁交给外部 helper。"""
            _SHUTDOWN_EVENT.set()
            if tray is not None:
                tray.request_stop()

        launcher.request_shutdown_fn = request_shutdown

        def diagnostics() -> bytes:
            """按需从内存快照构建诊断 zip，不把临时数据写入磁盘。

            Returns:
                bytes: 诊断 zip 内容。
            """
            from host.diagnostics import build_diagnostics_zip

            host = launcher._host
            if host is None:
                raise RuntimeError("服务尚未启动，无法导出诊断")
            task_history = list(host.task_history)
            task_logs: dict[str, list[str]] = {}
            if host.tasks is not None:
                records = list(host.tasks.list())
                task_history.extend(record.to_wire() for record in records)
                for record in records:
                    try:
                        lines = host.tasks.task_log(record.id)
                    except Exception:
                        lines = []
                    task_logs[record.id] = list(lines)[-30:]
            try:
                from host.logs import tail_all
            except ImportError:
                log_lines = []
            else:
                log_lines = tail_all(1000)
            settings = host.settings_reader() if host.settings_reader is not None else None
            app_update = getattr(host, "app_update", None)
            update = app_update.diagnostics_doc() if app_update is not None else None
            return build_diagnostics_zip(
                Path(host.library_root),
                settings=settings,
                task_history=task_history,
                log_lines=log_lines,
                task_logs=task_logs,
                update=update,
            )

        launcher.diagnostics_fn = diagnostics
        print(launcher.url, flush=True)
        from host.tray import Tray, message_box_yes_no
        from host.tray import available as tray_available

        if tray_available() and not args.no_tray:
            def confirm_quit() -> bool:
                """局域网客户端仍在访问时确认托盘退出。

                Returns:
                    bool: 无客户端或用户确认时允许退出。
                """
                # 库位置切换后 Launcher 持有的是新 host,客户端计数也要跟着走。
                host = launcher._host
                if host is None:
                    return True
                clients = host.lan_client_count()
                if clients <= 0:
                    return True
                return message_box_yes_no(
                    f"还有 {clients} 台局域网设备在访问,确定退出?"
                )

            tray = Tray(
                launcher.url,
                on_quit=launcher.stop,
                confirm_quit=confirm_quit,
            )
            tray.run()  # 阻塞到托盘「退出」(Ctrl+C 同样可退,见下)。
        else:
            _wait_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if tray is not None:
                tray.request_stop()
        finally:
            try:
                if launcher is not None:
                    launcher.stop()
            finally:
                instance.release()
    return 0


def _attach_parent_console() -> bool:
    """让无控制台的冻结程序复用启动它的终端。

    Windows 冻结包以 GUI 子系统构建,双击时不会创建命令行窗口。从
    cmd/PowerShell 启动时进程没有标准输出,这里附加父进程控制台并把
    ``sys.stdout`` / ``sys.stderr`` 接到 ``CONOUT$``,命令行子命令仍能打印
    帮助、进度与错误。父进程没有控制台(资源管理器双击)时附加失败,保持静默。

    Returns:
        bool: 附加并恢复标准输出时返回 ``True``;非 Windows、已有标准输出或
        父进程没有控制台时返回 ``False``。

    复杂度:
        时间/空间 O(1),两次系统调用。
    """
    if os.name != "nt" or sys.stdout is not None:
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        # ATTACH_PARENT_PROCESS: 附加到父进程控制台,不新建窗口。
        if not kernel32.AttachConsole(-1):
            return False
        # CONOUT$ 是字节流,按父控制台当前代码页编码,避免中文在 GBK 终端乱码。
        codepage = kernel32.GetConsoleOutputCP()
        encoding = "utf-8" if codepage in (0, 65001) else f"cp{codepage}"
        # 该流要交给 sys.stdout 长期持有,不能在这个函数里关闭。
        stream = open("CONOUT$", "w", encoding=encoding, errors="replace", buffering=1)  # noqa: SIM115
        sys.stdout = stream
        sys.stderr = stream
        return True
    except (OSError, AttributeError):
        return False


def main(argv=None) -> int:
    """解析并执行采集 CLI 子命令。

    Args:
        argv: 参数序列;``None`` 表示使用 ``sys.argv[1:]``。**空列表等价于
            ``["serve"]``** —— 冻结态双击不带任何参数,必须能直接启动观看服务,
            不能被 argparse 拒绝。

    Returns:
        int: 进程退出码。

    复杂度:
        时间/空间由具体子命令决定。
    """
    _attach_parent_console()
    apply_portable_environment()
    args_list = list(sys.argv[1:] if argv is None else argv)
    # 冻结态双击 = 无参数:按「启动观看服务」处理。
    if not args_list:
        args_list = ["serve"]
    # 更新 helper 是内部入口:参数由 host.update_helper 自己解析,不进入主编排器。
    if args_list[0] == "update-helper":
        from host.update_helper import main as update_helper_main

        return update_helper_main(args_list[1:])
    parser = _parser()
    args = parser.parse_args(args_list)
    global _ACTIVE_PLUGINS
    if args.command != "serve":
        _apply_storage_root_from_settings()
        _ACTIVE_PLUGINS = _plugin_manager(getattr(args, "plugin_dir", ()) or ())
    if args.command == "migrate-library" and not args.to_flat:
        if args.library_root is None:
            parser.error("旧派生目录迁移必须指定 --library-root")
        if args.game is not None or args.no_verify:
            parser.error("--game 与 --no-verify 仅适用于 --to-flat")
    try:
        if args.command == "index":
            return _index(args)
        if args.command == "collect":
            return _collect(args)
        if args.command == "verify":
            return _verify(args)
        if args.command == "prune":
            return _prune(args)
        if args.command == "uninstall":
            return _uninstall(args)
        if args.command == "migrate-library":
            return _migrate_library(args)
        if args.command == "gaps":
            return _gaps(args)
        if args.command == "plugin":
            return _plugin(args)
        if args.command == "update":
            return _update(args)
        if args.command == "serve":
            return _serve(args)
        print(f"{args.command} 未实现", file=sys.stderr)
        return 2
    except Exception as exc:  # CLI 边界统一转成非零退出码
        print(f"{type(exc).__name__}: {user_safe_text(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
