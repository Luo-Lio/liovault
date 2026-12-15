"""冻结包构建脚本:默认图标、``--icon`` 参数与命令拼装。"""

from pathlib import Path

from tools import build_smoke


def test_default_icon_is_brand_asset():
    """默认图标指向 viewer 品牌目录,且仓库内资源存在。"""
    publish_root = Path(build_smoke.__file__).resolve().parents[1]
    icon = build_smoke.default_icon_path(publish_root)
    assert icon == publish_root / "viewer" / "app" / "assets" / "brand" / "liovault.ico"
    assert icon.is_file()


def test_game_data_pairs_include_plugin_metadata(tmp_path):
    """插件清单随冻结包作为数据文件发布，模块仍由 collect-submodules 收集。"""
    games = tmp_path / "games"
    game = games / "demo"
    game.mkdir(parents=True)
    (game / "game.json").write_text("{}", encoding="utf-8")
    (game / "plugin.json").write_text("{}", encoding="utf-8")

    pairs = build_smoke.game_data_pairs(games)

    assert (game / "game.json", "games/demo") in pairs
    assert (game / "plugin.json", "games/demo") in pairs


def test_build_command_passes_icon_option(tmp_path):
    """构建命令带 ``--icon``,值为传入的图标路径。"""
    publish_root = tmp_path / "LioVault"
    icon = publish_root / "viewer" / "app" / "assets" / "brand" / "liovault.ico"

    command = build_smoke.build_command(publish_root, icon)

    index = command.index("--icon")
    assert command[index + 1] == str(icon)
    assert command[-1] == str(publish_root / "collector" / "cli.py")


def test_build_command_collects_plugin_runtime_dependencies(tmp_path):
    """插件代码不在发布树里，DOTABYSS 用的 msgpack 必须显式整包收集.

    fmod_toolkit 带 fmod.dll、pyfmodex 在其 importer 里是动态导入，
    两个包都必须显式整包收集，否则冻结包会在导纹理时因 DLL 加载
    失败整包报错。
    """
    command = build_smoke.build_command(tmp_path / "LioVault", tmp_path / "icon.ico")

    pairs = [
        (command[index], command[index + 1])
        for index, part in enumerate(command)
        if part == "--collect-all"
    ]
    assert ("--collect-all", "msgpack") in pairs
    assert ("--collect-all", "fmod_toolkit") in pairs
    assert ("--collect-all", "pyfmodex") in pairs
    # 繁简转换的词典是 opencc 包内数据文件，只收模块会在冻结包里丢词典。
    assert ("--collect-all", "opencc") in pairs


def test_build_command_uses_windowed_subsystem(tmp_path):
    """双击启动不创建命令行窗口,终端输出由启动代码附加父控制台。"""
    command = build_smoke.build_command(tmp_path / "LioVault", tmp_path / "icon.ico")

    assert "--windowed" in command
    assert "--hide-console" not in command
    # 文件夹形态:运行时与原生库都留在程序文件夹,不向 Temp 解压。
    assert "--onedir" in command
    assert "--onefile" not in command


def test_build_command_includes_vendor_when_present(tmp_path):
    """仓库根存在 vendor 时,构建命令把它作为包内数据目录。"""
    publish_root = tmp_path / "LioVault"
    vendor = tmp_path / "vendor" / "spine"
    vendor.mkdir(parents=True)
    (vendor / "spine-webgl.js").write_text("// spine\n", encoding="utf-8")

    command = build_smoke.build_command(publish_root, tmp_path / "icon.ico")

    assert f"{tmp_path / 'vendor'};vendor" in command


def test_build_command_omits_vendor_when_missing(tmp_path):
    """没有 vendor 时不生成空的数据目录参数。"""
    command = build_smoke.build_command(tmp_path / "LioVault", tmp_path / "icon.ico")

    assert not any(part.endswith(";vendor") for part in command)


def test_build_smoke_reports_missing_icon(tmp_path, capsys):
    """图标缺失时构建前报错退出,不跑 PyInstaller。"""
    code = build_smoke.build_smoke(icon_path=tmp_path / "missing.ico")

    assert code == build_smoke.EXIT_MISSING_ICON
    captured = capsys.readouterr()
    assert "图标文件不存在" in captured.err
    assert str(tmp_path / "missing.ico") in captured.err


def test_main_accepts_icon_argument(tmp_path, capsys):
    """命令行入口把 ``--icon`` 传给构建函数,缺失文件同样报错。"""
    missing = tmp_path / "missing.ico"
    code = build_smoke.main(["--icon", str(missing)])

    assert code == build_smoke.EXIT_MISSING_ICON
    assert "图标文件不存在" in capsys.readouterr().err


def test_build_smoke_requires_vendor(monkeypatch, capsys):
    """要求必带 vendor 时,目录缺失直接失败且不启动 PyInstaller。"""
    monkeypatch.setattr(build_smoke, "vendor_data_pair", lambda root: None)

    def fail(*args, **kwargs):
        raise AssertionError("缺少 vendor 时不应启动 PyInstaller")

    monkeypatch.setattr(build_smoke.subprocess, "run", fail)

    code = build_smoke.build_smoke(require_vendor=True)

    assert code == build_smoke.EXIT_MISSING_VENDOR
    assert "vendor" in capsys.readouterr().err


def test_main_passes_require_vendor(monkeypatch):
    """``--require-vendor`` 传到构建函数。"""
    seen = {}

    def fake(**kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(build_smoke, "build_smoke", fake)

    assert build_smoke.main(["--require-vendor"]) == 0
    assert seen == {"icon_path": None, "require_vendor": True}
