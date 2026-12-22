"""``dsv`` 无参数入口用例(冻结态双击走的正是这条路径)。

不带任何子命令时等价于 ``dsv serve``:不能被 argparse 拒绝;未知子命令仍必须失败。
"""

import os
import sys
from types import SimpleNamespace

import pytest

from collector.cli import _default_library_path_hint, _first_run_interactive, _library_arg, main
from collector.paths import default_library_path, default_vendor_root


class _FakeLauncher:
    """不监听端口或开浏览器的 Launcher 替身，供 CLI 接线用例使用。"""

    def __init__(self, library_root, viewer_root, games_root, *, vendor_root=None,
                 readonly_port=0, open_browser=True, dev_plugin_dirs=None):
        """保存构造参数并给出一个假端口。

        Args:
            library_root: 库根(用例断言其来源)。
            viewer_root: 观看层静态文件根。
            games_root: 游戏注册目录。
            vendor_root: 本机第三方运行时根目录。
            readonly_port: 请求的只读监听端口。
            open_browser: 是否允许编排器自动打开浏览器。
            dev_plugin_dirs: 未打包的开发插件仓目录。
        """
        self.library_root = library_root
        self.viewer_root = viewer_root
        self.games_root = games_root
        self.vendor_root = vendor_root
        self.readonly_port = readonly_port or 4321
        self.open_browser = open_browser
        self.dev_plugin_dirs = dev_plugin_dirs
        self.url = f"http://127.0.0.1:{self.readonly_port}/"
        self.stopped = False
        self._host = SimpleNamespace(
            lan_enabled=False,
            activate_fn=None,
            diagnostics_fn=None,
            lan_client_count=lambda: 0,
            task_history=[],
            tasks=None,
            settings_reader=None,
            version="0.0.1",
        )

    def stop(self) -> None:
        """标记已停止。"""
        self.stopped = True


def test_no_subcommand_equals_serve(monkeypatch):
    """显式空 argv 与无参数调用都走 ``serve``(两次都真的调用了 ``_serve``)。"""
    calls = []
    monkeypatch.setattr("collector.cli._serve", lambda args: (calls.append(args), 0)[1])
    assert main([]) == 0  # 显式空 argv
    monkeypatch.setattr(sys, "argv", ["dsv"])
    assert main() == 0  # 无参数调用
    assert len(calls) == 2


def test_unknown_subcommand_still_fails(monkeypatch, capsys):
    """未知子命令仍由 argparse 拒绝(fail-closed,不能被默认入口吞掉)。"""
    with pytest.raises(SystemExit):
        main(["nope"])


@pytest.mark.parametrize("no_browser", [False, True])
def test_serve_uses_default_library_path_when_flag_is_absent(monkeypatch, tmp_path, capsys, no_browser):
    """``dsv serve`` 省略 ``--library`` 时,库根来自 ``default_library_path()``(不是 cwd)。"""
    created = {}

    def fake_launch(library_root, viewer_root, games_root, **kwargs):
        """记录编排入口参数，返回假启动结果，不启动进程或浏览器。"""
        created["launcher"] = _FakeLauncher(
            library_root, viewer_root, games_root, **kwargs
        )
        return created["launcher"]

    from host.settings import Settings

    monkeypatch.setattr("collector.cli.default_library_path", lambda: tmp_path / "default-lib")
    # 设置文件在真实机器上可能已配置 libraryRoot;本用例只验证缺省回退。
    monkeypatch.setattr("collector.cli.load_settings", lambda: Settings())
    monkeypatch.setattr("collector.cli.launch", fake_launch)
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)
    # 真服务会一直阻塞;这里把「等待中断」换成一次键盘中断,让 _serve 走完整收尾路径。
    monkeypatch.setattr(
        "collector.cli._wait_forever",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    # --no-tray:测试环境不挂真托盘(Windows 上托盘会进消息泵且需要真服务)。
    assert main(["serve", "--no-tray"] + (["--no-browser"] if no_browser else [])) == 0
    assert created["launcher"].library_root == tmp_path / "default-lib"
    assert created["launcher"].vendor_root == default_vendor_root()
    assert created["launcher"].open_browser is not no_browser
    assert created["launcher"].stopped is True
    assert instance.released is True
    assert capsys.readouterr().out.strip() == "http://127.0.0.1:4321/"


def test_serve_uses_configured_library_from_settings(monkeypatch, tmp_path):
    """设置里已有 ``libraryRoot`` 时,``dsv serve`` 跟随它而不是默认目录。"""
    from host.settings import Settings

    configured = tmp_path / "configured-lib"
    created = {}

    def fake_launch(library_root, viewer_root, games_root, **kwargs):
        """记录启动参数,不监听端口。"""
        created["library_root"] = library_root
        return _FakeLauncher(library_root, viewer_root, games_root, **kwargs)

    monkeypatch.setattr(
        "collector.cli.load_settings", lambda: Settings(library_root=str(configured))
    )
    monkeypatch.setattr(
        "collector.cli.default_library_path",
        lambda: (_ for _ in ()).throw(AssertionError("不应回退默认库")),
    )
    monkeypatch.setattr("collector.cli.launch", fake_launch)
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)
    monkeypatch.setattr(
        "collector.cli._wait_forever",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    assert main(["serve", "--no-tray", "--no-browser"]) == 0
    assert created["library_root"] == configured
    assert instance.released is True


def test_serve_passes_plugin_dirs_to_launcher(monkeypatch, tmp_path):
    """``--plugin-dir`` 可重复，并按原顺序传给启动器。"""
    from host.settings import Settings

    first = tmp_path / "plugin-a"
    second = tmp_path / "plugin-b"
    created = {}

    def fake_launch(library_root, viewer_root, games_root, **kwargs):
        """记录启动参数，不监听端口。"""
        created["launcher"] = _FakeLauncher(library_root, viewer_root, games_root, **kwargs)
        return created["launcher"]

    monkeypatch.setattr(
        "collector.cli.load_settings",
        lambda: Settings(library_root=str(tmp_path / "library")),
    )
    monkeypatch.setattr("collector.cli.launch", fake_launch)
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)
    monkeypatch.setattr(
        "collector.cli._wait_forever",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    assert main([
        "serve", "--no-tray", "--no-browser",
        "--plugin-dir", str(first), "--plugin-dir", str(second),
    ]) == 0
    assert created["launcher"].dev_plugin_dirs == [first, second]
    assert instance.released is True


def test_collect_passes_plugin_dirs_to_plugin_manager(monkeypatch, tmp_path):
    """``collect --plugin-dir`` 可重复，并按原顺序传给插件管理器。"""
    from host.settings import Settings

    first = tmp_path / "plugin-a"
    second = tmp_path / "plugin-b"
    captured = {}

    def fake_manager(dev_dirs=()):
        """记录开发插件目录，不扫描真实插件。"""
        captured["dev_dirs"] = list(dev_dirs)
        return object()

    monkeypatch.setattr("collector.cli._ACTIVE_PLUGINS", None)
    monkeypatch.setattr(
        "collector.cli.load_settings",
        lambda: Settings(library_root=str(tmp_path / "library")),
    )
    monkeypatch.setattr("collector.cli._plugin_manager", fake_manager)
    monkeypatch.setattr("collector.cli._collect", lambda args: 0)

    assert main([
        "collect", "--game", "demo",
        "--plugin-dir", str(first), "--plugin-dir", str(second),
    ]) == 0
    assert captured["dev_dirs"] == [first, second]


def test_collect_binds_manifest_and_cache_for_plugin_hook(monkeypatch, tmp_path):
    """插件提供 build_collect_module 时，collect 用清单与缓存目录装配模块。"""
    from host.settings import Settings

    calls = {}
    collected = {}

    class FakeModule:
        """记录装配参数并返回一个替身模块。"""

        def build_collect_module(self, *, index_path, cache_dir, cdn):
            """记录参数，返回替身。"""
            calls["args"] = (index_path, cache_dir, cdn)
            return "bound-module"

    monkeypatch.setattr("collector.cli._ACTIVE_PLUGINS", None)
    monkeypatch.setattr(
        "collector.cli.load_settings",
        lambda: Settings(library_root=str(tmp_path)),
    )
    monkeypatch.setattr("collector.cli._plugin_manager", lambda dev_dirs=(): object())
    monkeypatch.setattr("collector.cli._module", lambda game: FakeModule())
    monkeypatch.setattr("collector.cli._default_cdn", lambda game, module: "https://cdn")
    monkeypatch.setattr(
        "collector.cli.collect", lambda *args, **kwargs: collected.update(kwargs)
    )

    assert main([
        "collect", "--game", "demo",
        "--index", str(tmp_path / "i.json"), "--cache", str(tmp_path / "cache"),
    ]) == 0
    assert calls["args"] == (tmp_path / "i.json", tmp_path / "cache", "https://cdn")
    assert collected["module"] == "bound-module"


def test_serve_reports_corrupt_settings_instead_of_falling_back(
    monkeypatch, capsys
):
    """设置损坏时给出明确错误并退出,不静默改用默认库。"""
    from host.settings import SettingsError

    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)

    def broken():
        raise SettingsError("settings.json 无法解析")

    monkeypatch.setattr("collector.cli.load_settings", broken)
    monkeypatch.setattr(
        "collector.cli.launch",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应启动")),
    )
    assert main(["serve", "--no-tray"]) == 1
    err = capsys.readouterr().err
    assert "SettingsError" in err
    assert "settings.json" in err
    assert instance.released is True


def test_explicit_library_flag_skips_settings(monkeypatch, tmp_path):
    """显式 ``--library`` 优先,连设置文件都不读。"""
    explicit = tmp_path / "explicit-lib"
    monkeypatch.setattr(
        "collector.cli.load_settings",
        lambda: (_ for _ in ()).throw(AssertionError("不应读设置")),
    )
    assert _library_arg(SimpleNamespace(library=explicit)) == explicit


def test_default_library_hint_follows_settings_without_creating(monkeypatch, tmp_path):
    """迁移提示用当前设置的库根,但不创建目录(干跑无副作用)。"""
    from host.settings import Settings

    configured = tmp_path / "configured-lib"
    monkeypatch.setattr(
        "collector.cli.load_settings", lambda: Settings(library_root=str(configured))
    )
    assert _default_library_path_hint() == configured
    assert not configured.exists()


def test_first_run_interactive_is_false_in_source_mode(monkeypatch):
    """源码态即使没有标准输出也不弹首次存储向导。"""
    monkeypatch.setattr("collector.cli.core_paths._is_frozen", lambda: False)
    monkeypatch.setattr(sys, "stdout", None)
    assert _first_run_interactive() is False


def test_library_arg_uses_supplied_settings_library_root(tmp_path):
    """serve 已读出的设置应直接提供库根，不重复读盘。"""
    from host.settings import Settings

    configured = tmp_path / "configured-lib"
    args = SimpleNamespace(library=None)
    assert _library_arg(args, Settings(library_root=str(configured))) == configured


def test_library_arg_tolerates_missing_library_attribute(tmp_path):
    """index 等没有 --library 的子命令按设置回退,不再 AttributeError。"""
    from host.settings import Settings

    configured = tmp_path / "configured-lib"
    assert _library_arg(SimpleNamespace(), Settings(library_root=str(configured))) == configured


def test_serve_storage_flag_passes_root_to_prepare_storage(monkeypatch, tmp_path):
    """serve --storage 把显式根交给首次启动准备函数。"""
    from host.settings import Settings

    calls = []
    selected = tmp_path / "selected"

    def fake_prepare(settings, **kwargs):
        calls.append((settings, kwargs))
        return Settings(storage_root=str(selected), library_root=str(selected / "library-root"))

    monkeypatch.setattr("collector.cli.prepare_storage", fake_prepare)
    monkeypatch.setattr("collector.cli.ensure_library", lambda _root: None)
    monkeypatch.setattr("collector.cli.launch", lambda *args, **kwargs: _FakeLauncher(*args, **kwargs))
    monkeypatch.setattr(
        "collector.cli._wait_forever",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)

    assert main(["serve", "--storage", str(selected), "--no-tray", "--no-browser"]) == 0
    assert calls and calls[0][1] == {"storage": selected, "pin_library": True}
    assert instance.released is True


def test_serve_with_configured_storage_does_not_open_first_run(monkeypatch, tmp_path):
    """settings 已有 storageRoot 时，即使满足双击条件也不调用向导。"""
    from host.settings import Settings

    configured = tmp_path / "configured-storage"
    monkeypatch.setattr(
        "collector.cli.load_settings",
        lambda: Settings(storage_root=str(configured), library_root=str(configured / "library-root")),
    )
    monkeypatch.setattr("collector.cli._first_run_interactive", lambda: True)
    monkeypatch.setattr(
        "collector.cli.prepare_storage",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应调用首次向导")),
    )
    monkeypatch.setattr("collector.cli.ensure_library", lambda _root: None)
    monkeypatch.setattr("collector.cli.launch", lambda *args, **kwargs: _FakeLauncher(*args, **kwargs))
    monkeypatch.setattr(
        "collector.cli._wait_forever",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)

    assert main(["serve", "--no-tray", "--no-browser"]) == 0
    assert instance.released is True


def test_serve_cancelled_first_run_exits_and_releases_instance(monkeypatch, capsys):
    """向导取消后服务退出，并在 finally 中释放单实例锁。"""
    calls = []
    monkeypatch.setattr("collector.cli._first_run_interactive", lambda: True)
    monkeypatch.setattr(
        "collector.cli.prepare_storage",
        lambda settings, **kwargs: (calls.append(kwargs), None)[1],
    )
    monkeypatch.setattr(
        "collector.cli._plugin_manager",
        lambda: (_ for _ in ()).throw(AssertionError("取消后不应初始化插件")),
    )
    instance = _FakeSingleInstance(acquired=True)
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)

    assert main(["serve"]) == 0
    assert calls == [{"interactive": True}]
    assert "未选择存储位置,已退出" in capsys.readouterr().err
    assert instance.released is True


class _FakeSingleInstance:
    """不触碰操作系统互斥资源的 CLI 单实例替身。"""

    def __init__(self, *, acquired):
        self.acquired = acquired
        self.released = False

    def acquire(self):
        return self.acquired

    def release(self):
        self.released = True


def test_serve_existing_instance_activation_success_skips_launch(monkeypatch, capsys):
    """已有实例唤起成功时不启动第二个服务，并返回零。"""
    from host.settings import Settings

    instance = _FakeSingleInstance(acquired=False)
    ports = []
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)
    monkeypatch.setattr("collector.cli.load_settings", lambda: Settings(port=10721), raising=False)
    monkeypatch.setattr(
        "collector.cli.activate_existing",
        lambda candidates: (ports.extend(candidates), True)[1],
        raising=False,
    )
    monkeypatch.setattr(
        "collector.cli.launch",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应再次启动")),
    )

    from collector.cli import main

    assert main(["serve", "--port", "8099", "--no-browser", "--no-tray"]) == 0
    assert ports == [8099, 10721]
    assert capsys.readouterr().out.strip() == "已在运行,已打开主页"
    assert not instance.released


def test_serve_existing_instance_activation_failure_returns_one(monkeypatch, capsys):
    """已有实例唤起失败时提示错误，不启动服务且返回一。"""
    from host.settings import Settings

    instance = _FakeSingleInstance(acquired=False)
    ports = []
    monkeypatch.setattr("collector.cli.SingleInstance", lambda: instance, raising=False)
    monkeypatch.setattr("collector.cli.load_settings", lambda: Settings(port=10721), raising=False)
    monkeypatch.setattr(
        "collector.cli.activate_existing",
        lambda candidates: (ports.extend(candidates), False)[1],
        raising=False,
    )
    monkeypatch.setattr(
        "collector.cli.launch",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不应启动")),
    )

    from collector.cli import main

    assert main(["serve", "--no-tray"]) == 1
    assert ports == [10721]
    assert "已有实例" in capsys.readouterr().err
    assert not instance.released


@pytest.mark.skipif(os.name != "nt", reason="LOCALAPPDATA 分支只在 Windows 上生效")
def test_default_library_path_is_created_under_localappdata(tmp_path, monkeypatch):
    """默认库目录落在 ``%LOCALAPPDATA%/dmm-story-vault/library-root`` 且**首次调用即创建**。"""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    path = default_library_path()
    assert path.is_dir()
    assert path == tmp_path / "local" / "dmm-story-vault" / "library-root"
