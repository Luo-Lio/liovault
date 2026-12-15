"""构建 PyInstaller 文件夹(onedir)产物并输出冒烟产物大小。

文件夹形态把运行时与 ``fmod.dll`` 等原生库放在 exe 同目录的程序文件夹里,
不再每次启动解压到 Temp,杀毒软件的启发式拦截概率远低于单文件形态;
单文件 ``--onefile`` 仅在显式改回构建命令时使用。

打包契约见 ``docs/technical/development.md`` 的构建说明:

- ``viewer/`` 按**数据目录**打进包;
- ``games/`` 只带数据文件(``index.json`` 与每个 ``<id>/game.json``),
  **不带** ``__pycache__``;游戏模块本身走 ``--collect-submodules games`` 作为代码收集;
- ``host/`` 必须显式收集(``--collect-submodules host`` 与 ``--hidden-import host.launcher``);
- ``vendor/`` 从仓库根打进包内 ``vendor/``,供 Spine 与 Live2D 页面按 ``/vendor/`` 加载;
  目录缺失时默认只警告,``--require-vendor`` 下直接失败;
- ``--icon`` 指定 exe 图标,缺省为 ``viewer/app/assets/brand/liovault.ico``;
  文件不存在时构建前直接报错,不静默省略;
- 以 GUI 子系统构建(``--windowed``):双击启动不创建命令行窗口;从现有终端
  启动时由 ``collector.cli._attach_parent_console()`` 附加父控制台,命令行
  子命令的输出不受影响;
- ``av``(PyAV)必须按整包收集:它自身不带 PyInstaller hook,而 DOTABYSS 音频导出
  依赖其中的原生扩展与 FFmpeg 动态库,漏收集只会在冻结包导出音频时报缺编码器;
- ``fmod_toolkit`` 与 ``pyfmodex`` 必须按整包收集:前者带 ``fmod.dll``,后者在
  ``fmod_toolkit.importer`` 里是函数内动态导入,静态分析漏掉时会以
  ``PyInstallerImportError`` 冒充 DLL 缺失把整包导出拖垮;显式收集两包兜底,
  运行时再由 ``collector.unity.ensure_unity_export_importable`` 降级;
- ``msgpack`` 是 DOTABYSS 插件的运行期依赖(``masterdata.py`` 顶层导入)。插件代码
  不在发布树里,静态分析看不到这个导入,必须显式整包收集,否则更新状态与插件
  页面会在冻结包里报 ``ModuleNotFoundError``;
- ``opencc`` 必须按整包收集:繁简转换的配置与词典是包内数据文件,只收集 Python
  模块会在冻结包里丢词典,简体译文因此转换失败;源码态缺失时只影响简体选项,
  不影响繁中原文。

冻结态定位:``collector.paths.resource_root()`` 在 ``sys.frozen`` 下返回
``sys._MEIPASS``,上述数据目录都以 ``_MEIPASS`` 为根,例如
``<_MEIPASS>/viewer/index.html``、``<_MEIPASS>/games/tskx/game.json``。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

#: 品牌图标相对发布根的位置。
DEFAULT_ICON_RELATIVE = Path("viewer") / "app" / "assets" / "brand" / "liovault.ico"

#: 图标缺失时的退出码。
EXIT_MISSING_ICON = 2

#: 要求携带 ``vendor/`` 但目录缺失时的退出码。
EXIT_MISSING_VENDOR = 3


def _add_data(pairs: list[tuple[Path, str]]) -> list[str]:
    """把 (源路径, 包内目标目录) 列表展开成 PyInstaller 的 ``--add-data`` 参数。

    Args:
        pairs: 每项为 ``(本机源路径, 包内目标目录)``。

    Returns:
        list[str]: 交替出现的 ``--add-data`` 与 ``"<源>;<目标>"`` 参数。

    复杂度:
        时间 O(参数个数)；空间 O(参数个数)。
    """
    args: list[str] = []
    for source, target in pairs:
        args += ["--add-data", f"{source};{target}"]
    return args


def game_data_pairs(games_source: Path) -> list[tuple[Path, str]]:
    """列出 ``games/`` 下需要作为**数据**打包的文件(不含 ``__pycache__``)。

    Args:
        games_source: 仓库内的 ``games/`` 目录。

    Returns:
        list[tuple[Path, str]]: ``index.json`` 与每个 ``<id>/game.json`` 的
        ``(源路径, 包内目标目录)`` 对;目录不存在时返回空列表。

    复杂度:
        时间 O(游戏目录数)；空间 O(游戏目录数)。

    说明:
        逐个游戏只带 ``game.json`` 而不是整目录:``--add-data`` 是整目录拷贝,
        带整个 ``games/`` 会把 ``__pycache__`` 一并打进包(违反 I7);游戏代码
        由 ``--collect-submodules games`` 以模块方式收集,不依赖目录拷贝。
    """
    if not games_source.is_dir():
        return []
    pairs: list[tuple[Path, str]] = []
    index = games_source / "index.json"
    if index.is_file():
        pairs.append((index, "games"))
    for manifest in sorted(games_source.glob("*/game.json")):
        pairs.append((manifest, f"games/{manifest.parent.name}"))
    for manifest in sorted(games_source.glob("*/plugin.json")):
        pairs.append((manifest, f"games/{manifest.parent.name}"))
    return pairs


def vendor_data_pair(workspace_root: Path) -> tuple[Path, str] | None:
    """返回仓库根 ``vendor/`` 的打包对。

    Args:
        workspace_root: 发布树根的父目录(仓库根)。

    Returns:
        tuple[Path, str] | None: ``(vendor 源路径, "vendor")``;目录不存在时
        ``None``。

    复杂度:
        时间/空间 O(1)。
    """
    vendor = Path(workspace_root) / "vendor"
    if vendor.is_dir():
        return vendor, "vendor"
    return None


def default_icon_path(publish_root: Path) -> Path:
    """返回默认的 exe/托盘品牌图标路径。

    Args:
        publish_root: 发布树根(``LioVault/``)。

    Returns:
        Path: ``<发布根>/viewer/app/assets/brand/liovault.ico``。

    复杂度:
        时间/空间 O(1)。
    """
    return Path(publish_root) / DEFAULT_ICON_RELATIVE


def build_command(publish_root: Path, icon_path: Path) -> list[str]:
    """拼装 PyInstaller 构建命令(纯函数,便于测试)。

    Args:
        publish_root: 发布树根(``LioVault/``)。
        icon_path: 可执行文件图标(``.ico``);调用方负责确认存在。

    Returns:
        list[str]: 可直接交给 ``subprocess.run`` 的参数列表。

    复杂度:
        时间/空间 O(游戏目录数 + 参数个数)。
    """
    publish_root = Path(publish_root).resolve()
    workspace_root = publish_root.parent
    entrypoint = publish_root / "collector" / "cli.py"
    games_source = publish_root / "games"
    dist_path = workspace_root / "dist" / "smoke"
    work_path = workspace_root / "build" / "smoke"
    spec_path = workspace_root / "build" / "smoke"

    data_pairs = [
        (publish_root / "viewer", "viewer"),
    ]
    data_pairs += game_data_pairs(games_source)
    vendor_pair = vendor_data_pair(workspace_root)
    if vendor_pair is not None:
        data_pairs.append(vendor_pair)

    return [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--windowed",
        "--name",
        "dsv",
        "--icon",
        str(icon_path),
        "--paths",
        str(publish_root),
        "--distpath",
        str(dist_path),
        "--workpath",
        str(work_path),
        "--specpath",
        str(spec_path),
        "--collect-submodules",
        "core",
        "--collect-submodules",
        "collector",
        "--collect-submodules",
        "host",
        "--collect-submodules",
        "games",
        "--hidden-import",
        "host.launcher",
        "--collect-all",
        "UnityPy",
        "--collect-all",
        "PIL",
        "--collect-all",
        "fmod_toolkit",
        "--collect-all",
        "pyfmodex",
        "--collect-all",
        "cricodecs",
        "--collect-all",
        "archspec",
        "--collect-all",
        "av",
        "--collect-all",
        "msgpack",
        "--collect-all",
        "opencc",
        *_add_data(data_pairs),
        str(entrypoint),
    ]


def _resolve_icon(icon_path: Path | None, publish_root: Path) -> Path:
    """把 ``--icon`` 参数解析成绝对路径;相对路径按发布根解析。

    Args:
        icon_path: 命令行传入的图标路径;``None`` 表示用默认品牌图标。
        publish_root: 发布树根(``LioVault/``)。

    Returns:
        Path: 绝对路径(不保证存在)。

    复杂度:
        时间/空间 O(1)。
    """
    target = default_icon_path(publish_root) if icon_path is None else Path(icon_path).expanduser()
    if not target.is_absolute():
        target = publish_root / target
    return target.resolve()


def build_smoke(icon_path: Path | None = None, *, require_vendor: bool = False) -> int:
    """使用固定参数构建 ``dsv`` 单文件可执行程序。

    Args:
        icon_path: 可执行文件图标;``None`` 时用
            ``viewer/app/assets/brand/liovault.ico``。相对路径按发布根解析。
        require_vendor: 缺少仓库根 ``vendor/`` 时直接失败;发布构建应带上。

    Returns:
        int: PyInstaller 的退出码;图标缺失时为 :data:`EXIT_MISSING_ICON`,
        缺 ``vendor/`` 且要求必带时为 :data:`EXIT_MISSING_VENDOR`。

    复杂度:
        时间复杂度由 PyInstaller 构建过程决定；空间复杂度由构建产物决定。
    """
    publish_root = Path(__file__).resolve().parents[1]
    target_icon = _resolve_icon(icon_path, publish_root)
    if not target_icon.is_file():
        print(f"构建终止: 图标文件不存在: {target_icon}", file=sys.stderr)
        return EXIT_MISSING_ICON
    if vendor_data_pair(publish_root.parent) is None:
        message = (
            "未找到 vendor/,冻结包将缺少 Spine/Live2D 运行时;"
            "先运行 tools/vendor_live2d.py 并放入官方 Spine 运行时"
        )
        if require_vendor:
            print(f"构建终止: {message}", file=sys.stderr)
            return EXIT_MISSING_VENDOR
        print(f"警告: {message}", file=sys.stderr)

    command = build_command(publish_root, target_icon)
    dist_path = Path(command[command.index("--distpath") + 1])
    # onedir 产物是 dist/smoke/dsv/ 文件夹,exe 在文件夹根。
    artifact_dir = dist_path / "dsv"
    artifact = artifact_dir / "dsv.exe"

    print("构建命令:")
    print(" ".join(f'"{part}"' if " " in part else part for part in command))
    started = time.perf_counter()
    completed = subprocess.run(command, cwd=publish_root, check=False)
    elapsed = time.perf_counter() - started
    print(f"构建耗时: {elapsed:.3f} 秒")
    print(f"构建退出码: {completed.returncode}")
    if completed.returncode == 0 and artifact.is_file():
        total = sum(p.stat().st_size for p in artifact_dir.rglob("*") if p.is_file())
        print(f"产物: {artifact}")
        print(f"产物文件夹字节数: {total}")
    else:
        print(f"产物未生成: {artifact}")
    return completed.returncode


def main(argv: list[str] | None = None) -> int:
    """命令行入口:解析 ``--icon`` 与 ``--require-vendor`` 后执行构建。

    Args:
        argv: 参数序列;``None`` 表示 ``sys.argv[1:]``。

    Returns:
        int: PyInstaller 退出码;图标缺失时为 :data:`EXIT_MISSING_ICON`,
        缺 ``vendor/`` 且要求必带时为 :data:`EXIT_MISSING_VENDOR`。

    复杂度:
        时间/空间由 PyInstaller 构建过程决定。
    """
    parser = argparse.ArgumentParser(description="构建 dsv 冻结冒烟包")
    parser.add_argument(
        "--icon",
        type=Path,
        default=None,
        help="可执行文件图标(.ico);缺省为 viewer/app/assets/brand/liovault.ico",
    )
    parser.add_argument(
        "--require-vendor",
        action="store_true",
        help="缺少仓库根 vendor/ 时直接失败;发布构建应带上",
    )
    args = parser.parse_args(argv)
    return build_smoke(icon_path=args.icon, require_vendor=args.require_vendor)


if __name__ == "__main__":
    raise SystemExit(main())
