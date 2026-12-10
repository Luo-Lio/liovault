"""从模板生成一个新游戏插件的源目录与页面骨架。

用法::

    python -B tools/new_game_plugin.py --id example --name 示例游戏

生成::

    games/example/plugin.json
    games/example/game.json
    games/example/example/__init__.py
    games/example/example/module.py
    viewer/app/games/example/index.html
    viewer/app/games/example/page.css
    viewer/app/games/example/page.js

只写新文件，不覆盖已有目录，也不改 ``games/index.json``：插件从
``games/<id>/plugin.json`` 发现，不需要再登记到索引。
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

#: 发布树根。
PUBLISH_ROOT = Path(__file__).resolve().parents[1]

#: 模板目录。
TEMPLATE_ROOT = PUBLISH_ROOT / "templates" / "game-plugin"

#: 与 ``core.plugins`` 保持一致的插件 id 规则。
_PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_-]*$")

#: 模板文件后缀；生成时去掉。
_TEMPLATE_SUFFIX = ".in"


class NewPluginError(RuntimeError):
    """模板生成失败。"""


def _render(text: str, values: dict[str, str]) -> str:
    """替换模板占位符。"""
    for token, value in values.items():
        text = text.replace(token, value)
    return text


def _targets(publish_root: Path, plugin_id: str) -> list[tuple[Path, Path]]:
    """列出 ``(模板文件, 目标文件)`` 对。"""
    if not TEMPLATE_ROOT.is_dir():
        raise NewPluginError(f"模板目录不存在: {TEMPLATE_ROOT}")
    pairs: list[tuple[Path, Path]] = []
    for path in sorted(TEMPLATE_ROOT.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(TEMPLATE_ROOT)
        parts = list(relative.parts)
        if parts[0] == "package":
            parts = parts[1:]
            target = publish_root / "games" / plugin_id
        elif parts[0] == "viewer":
            parts = [plugin_id if part == "__PLUGIN_ID__" else part for part in parts[1:]]
            target = publish_root / "viewer"
        else:
            target = publish_root / "games" / plugin_id
        name = parts[-1]
        if name.endswith(_TEMPLATE_SUFFIX):
            parts[-1] = name[: -len(_TEMPLATE_SUFFIX)]
        target = target.joinpath(*parts)
        pairs.append((path, target))
    return pairs


def create_plugin(
    publish_root: Path,
    plugin_id: str,
    name: str,
    *,
    min_app_version: str,
) -> list[Path]:
    """按模板生成插件源与观看层页面。

    Args:
        publish_root: ``LioVault/`` 发布树根。
        plugin_id: 插件 id，同时是目录名与 ``games.<id>`` 包名。
        name: 展示名称。
        min_app_version: 写入 ``plugin.json`` 的最低主程序版本。

    Returns:
        list[Path]: 实际写出的文件路径。

    Raises:
        NewPluginError: id 非法、名称含控制字符、目标已存在或写盘失败。

    复杂度:
        时间 O(模板文件数),空间 O(模板总字节数)。
    """
    text = name.strip()
    if not text or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise NewPluginError("名称必须是非空、无控制字符的文本")
    if not _PLUGIN_ID.fullmatch(plugin_id):
        raise NewPluginError("插件 id 只能使用小写字母、数字、下划线与连字符，且以字母开头")
    root = Path(publish_root)
    game_dir = root / "games" / plugin_id
    viewer_dir = root / "viewer" / "app" / "games" / plugin_id
    for path in (game_dir, viewer_dir):
        if path.exists():
            raise NewPluginError(f"目标已存在，不覆盖: {path}")

    values = {
        "__MIN_APP_VERSION__": min_app_version,
        "__GAME_NAME_JSON__": json.dumps(text, ensure_ascii=False)[1:-1],
        "__GAME_NAME_HTML__": html.escape(text, quote=True),
        "__GAME_NAME__": text,
        "__PLUGIN_ID__": plugin_id,
    }
    written: list[Path] = []
    try:
        for template, target in _targets(root, plugin_id):
            content = _render(template.read_text(encoding="utf-8"), values)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(target)
    except OSError as exc:
        raise NewPluginError(f"写入插件模板失败: {exc}") from exc
    return written


def _parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="new-game-plugin")
    parser.add_argument("--id", required=True, help="插件 id（小写字母开头）")
    parser.add_argument("--name", required=True, help="游戏展示名称")
    parser.add_argument(
        "--root",
        type=Path,
        default=PUBLISH_ROOT,
        help="LioVault 发布树根",
    )
    parser.add_argument(
        "--min-app-version",
        default=None,
        help="最低主程序版本；缺省使用当前版本",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """生成入口，返回进程退出码。"""
    args = _parser().parse_args(argv)
    min_version = args.min_app_version
    if min_version is None:
        from core.version import APP_VERSION

        min_version = APP_VERSION
    try:
        written = create_plugin(
            Path(args.root),
            args.id,
            args.name,
            min_app_version=min_version,
        )
    except NewPluginError as exc:
        print(f"生成插件失败: {exc}", file=sys.stderr)
        return 1
    for path in written:
        print(path)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
