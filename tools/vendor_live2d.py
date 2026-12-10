"""把 Live2D 播放层依赖的第三方运行时拷进 ``vendor/live2d/`` 并改写裸导入。

播放层只依赖 MIT 许可的第三方包,不打包进仓库(``vendor/`` 已被 ``.gitignore``
忽略),由本脚本按需从本机 npm 目录取:

- ``pixi.js`` 7.4.3 的 ``dist/pixi.mjs``:渲染器与 Pixi 主体;
- ``@pixi/sound`` 5.2.3 的 ``dist/pixi-sound.mjs``:Live2D 运行库引用的音频模块;
- ``@pixi/unsafe-eval`` 7.4.3 的三个模块:Pixi 7 的 uniform 同步默认用 ``new Function``,
  宿主的 CSP 不允许,必须换成该包的无 eval 实现;
- ``pixi-live2d-display-advanced`` 1.1.0 的 ``dist/cubism4.es.js``:Cubism 4 绑定;
- 官方 ``Live2DCubismCore``(``live2dcubismcore.min.js``,随包分发,许可见文件头)。

改写原因:宿主页面用 ``Content-Security-Policy: script-src 'self'``,内联的
``<script type="importmap">`` 会被直接拦掉,所以裸模块名(``@pixi/core`` 等)必须
换成同源相对路径。三个 ``@pixi/*`` 子包都指向同一个 ``pixi.mjs``,这样 Pixi 只有
一份实例,Cubism 绑定与渲染器的对象才能互认。``@pixi/unsafe-eval`` 的内部相对
导入也一并改名,保持平铺目录内自洽。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

#: 目标文件名 → (源文件相对 npm 根目录的路径, 额外的相对路径改写)。
SOURCES = {
    "pixi.mjs": ("pixi.js/dist/pixi.mjs", {}),
    "pixi-sound.mjs": ("@pixi/sound/dist/pixi-sound.mjs", {}),
    "cubism4.es.js": ("pixi-live2d-display-advanced/dist/cubism4.es.js", {}),
    "unsafe-eval.mjs": (
        "@pixi/unsafe-eval/lib/index.mjs",
        {"./install.mjs": "./unsafe-eval-install.mjs"},
    ),
    "unsafe-eval-install.mjs": (
        "@pixi/unsafe-eval/lib/install.mjs",
        {"./syncUniforms.mjs": "./unsafe-eval-sync.mjs"},
    ),
    "unsafe-eval-sync.mjs": ("@pixi/unsafe-eval/lib/syncUniforms.mjs", {}),
}
#: 裸模块名到同源相对路径的映射。``@pixi/*`` 全部共用 ``pixi.mjs``,保持单实例。
REWRITES = {
    "@pixi/core": "./pixi.mjs",
    "@pixi/display": "./pixi.mjs",
    "@pixi/assets": "./pixi.mjs",
    "@pixi/sound": "./pixi-sound.mjs",
}
#: 裸模块名只可能是这几个;JS 注释里的 ``import('pixi.js')`` 类型标注不算导入。
BARE = tuple(REWRITES)
#: 根模块自己不需要改写:它不 import 自己,里面的同名字符串是别的东西
#: (扩展名、缓存键),改了反而出错。
ROOTS = frozenset({"pixi.mjs"})


def rewrite(text: str, extra: dict[str, str] | None = None) -> str:
    """把 vendored 文件里的裸模块名与内部相对路径换成目标目录里的文件名。

    Args:
        text: 原始模块源码。
        extra: 该文件额外的相对路径改写;``None`` 表示只改裸模块名。

    Returns:
        str: 改写后的源码。

    复杂度:
        时间 O(源码长度),空间 O(源码长度)。
    """
    for bare, target in {**REWRITES, **(extra or {})}.items():
        text = text.replace(f'"{bare}"', f'"{target}"').replace(f"'{bare}'", f"'{target}'")
    return text


def main(argv: list[str] | None = None) -> int:
    """拷贝并改写运行时文件。

    Args:
        argv: 命令行参数;``None`` 表示读 ``sys.argv``。

    Returns:
        int: 进程退出码;0 表示全部就位。

    复杂度:
        时间 O(文件总字节),空间 O(单文件字节)。
    """
    parser = argparse.ArgumentParser(description="准备 vendor/live2d 运行时")
    parser.add_argument("--node-modules", required=True, help="本机 node_modules 目录")
    parser.add_argument("--core", required=True, help="live2dcubismcore.min.js 路径")
    parser.add_argument("--out", default=None, help="输出目录;缺省为仓库根 vendor/live2d")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[2]
    out = Path(args.out) if args.out else root / "vendor" / "live2d"
    modules = Path(args.node_modules)
    core = Path(args.core)
    if not core.is_file():
        print(f"找不到 Cubism Core:{core}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)

    for name, (relative, extra) in SOURCES.items():
        source = modules / relative
        if not source.is_file():
            print(f"找不到 {relative}(用 npm 安装 pixi.js、@pixi/sound、@pixi/unsafe-eval、"
                  "pixi-live2d-display-advanced 后再跑)", file=sys.stderr)
            return 1
        text = source.read_text(encoding="utf-8")
        if name not in ROOTS:
            text = rewrite(text, extra)
        leftover = [bare for bare in (*BARE, *extra) if f'"{bare}"' in text or f"'{bare}'" in text]
        if leftover:
            print(f"{name} 仍有未改写的导入:{leftover[:3]}", file=sys.stderr)
            return 1
        (out / name).write_text(text, encoding="utf-8", newline="\n")
        print(f"{name}\t{(out / name).stat().st_size}")

    (out / core.name).write_bytes(core.read_bytes())
    print(f"{core.name}\t{(out / core.name).stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
