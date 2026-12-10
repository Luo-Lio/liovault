# tests/core/test_registry.py
from core.registry import load_game_modules


def test_missing_games_directory_is_empty():
    """没有注册目录且没有插件时,游戏集合为空。"""
    import pathlib

    assert load_game_modules(pathlib.Path("does-not-exist") / "nope") == {}


def test_every_shipped_game_directory_is_declared(repo_root):
    # 主页注册表按**目录名**枚举游戏,入口却来自 index.json:目录存在但没声明时
    # 不报错,游戏只会静默缺席(DOTABYSS 注册时踩到过)。把两者钉在一起。
    import json

    index = json.loads((repo_root / "games" / "index.json").read_text(encoding="utf-8"))
    declared = {item["id"] for item in index["games"]}
    shipped = {
        path.name
        for path in (repo_root / "games").iterdir()
        if path.is_dir() and not path.name.startswith((".", "_"))
    }
    assert shipped == declared
