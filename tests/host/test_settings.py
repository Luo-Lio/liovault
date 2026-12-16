"""设置模块用例:缺省、合并校验、原子写、损坏报错。"""

import json

import pytest

from host.settings import (
    DEFAULT_PORT,
    Settings,
    SettingsError,
    load_settings,
    save_settings,
)


@pytest.fixture(autouse=True)
def _settings_dir(tmp_path, monkeypatch):
    """把设置文件指到临时目录(不碰真实用户数据)。"""
    monkeypatch.setattr(
        "host.settings.settings_path",
        lambda: tmp_path / "settings.json",
    )
    return tmp_path


def test_defaults_port_10721_lan_off():
    """缺省:端口 10721、局域网关、全部网卡、下载并发 16、任务保留 7 天。"""
    s = Settings()
    assert s.port == DEFAULT_PORT == 10721
    assert s.lan_enabled is False
    assert s.lan_address == "0.0.0.0"
    assert s.download_workers == 16
    assert s.task_retention_days == 7
    assert s.to_dict()["taskRetentionDays"] == 7
    assert s.library_root == ""
    assert s.storage_root == ""
    assert s.to_dict()["storageRoot"] == ""
    assert not hasattr(s, "keep_generations")


def test_load_missing_file_returns_defaults_without_writing(_settings_dir):
    """文件不存在 → 缺省,且不落盘。"""
    s = load_settings()
    assert s.port == 10721
    assert not (_settings_dir / "settings.json").is_file()


def test_roundtrip_save_and_load(_settings_dir):
    """落盘后原样读回。"""
    save_settings(
        Settings(
            port=1234, lan_enabled=True, download_workers=16,
            library_root="D:/lib", task_retention_days=30,
            storage_root=str(_settings_dir / "storage"),
        )
    )
    s = load_settings()
    assert (
        s.port, s.lan_enabled, s.download_workers, s.library_root,
        s.task_retention_days, s.storage_root,
    ) == (1234, True, 16, "D:/lib", 30, str(_settings_dir / "storage"))
    assert json.loads((_settings_dir / "settings.json").read_text(encoding="utf-8"))[
        "taskRetentionDays"
    ] == 30


def test_update_repo_is_not_a_user_setting():
    """更新源是构建常量，旧 settings.json 里的 updateRepo 被忽略。"""
    s = Settings.from_dict({"updateRepo": "owner/repo"})
    assert "updateRepo" not in s.to_dict()
    assert not hasattr(s, "update_repo")


def test_legacy_update_repo_is_dropped_on_save(_settings_dir):
    """旧文件里的 updateRepo 不再生效，下一次保存会把它清掉。"""
    path = _settings_dir / "settings.json"
    path.write_text(
        '{"schema": 1, "updateRepo": "owner/repo", "port": 1234}\n',
        encoding="utf-8",
    )
    s = load_settings()
    assert s.port == 1234
    save_settings(s)
    assert "updateRepo" not in json.loads(path.read_text(encoding="utf-8"))


def test_legacy_keep_generations_is_ignored(_settings_dir):
    """旧 settings.json 里的 keepGenerations 不再生效,也不会写回。"""
    path = _settings_dir / "settings.json"
    path.write_text('{"schema": 1, "keepGenerations": 0, "port": 1234}\n', encoding="utf-8")
    s = load_settings()
    assert s.port == 1234
    save_settings(s)
    assert "keepGenerations" not in json.loads(path.read_text(encoding="utf-8"))


def test_legacy_settings_without_storage_root_use_empty_default(_settings_dir):
    """旧设置文件缺少 ``storageRoot`` 时取空串。"""
    path = _settings_dir / "settings.json"
    path.write_text('{"schema": 1, "port": 1234}\n', encoding="utf-8")

    assert load_settings().storage_root == ""


def test_storage_root_rejects_relative_path_and_non_string():
    """存储根必须是字符串绝对路径。"""
    with pytest.raises(SettingsError, match=r"storageRoot=.*绝对路径"):
        Settings.from_dict({"storageRoot": "relative/storage"})
    with pytest.raises(SettingsError, match=r"storageRoot=.*字符串"):
        Settings.from_dict({"storageRoot": 9})


def test_corrupt_file_raises_not_overwritten(_settings_dir):
    """损坏的设置显式报错;重新保存是用户的修复手段,允许覆盖坏文件。"""
    path = _settings_dir / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings()
    # 保存合法设置可以覆盖坏文件(修复路径),覆盖后能正常读回。
    save_settings(Settings(port=10721))
    assert load_settings().port == 10721


def test_field_validation_rejects_bad_values():
    """已知键取值非法 → 报错(不让坏值悄悄变缺省)。"""
    for bad in (
        {"port": 70000}, {"port": 0.5}, {"port": True}, {"port": "x"},
        {"lanEnabled": 1}, {"lanAddress": ""}, {"lanAddress": 5},
        {"downloadWorkers": 0}, {"downloadWorkers": 33}, {"downloadWorkers": True},
        {"downloadWorkers": "8"},
        {"taskRetentionDays": 2}, {"taskRetentionDays": 366},
        {"taskRetentionDays": True}, {"taskRetentionDays": 7.5},
        {"taskRetentionDays": "7"},
        {"libraryRoot": 9}, {"schema": 2},
    ):
        with pytest.raises(SettingsError):
            Settings.from_dict(bad)


def test_task_retention_accepts_boundaries_and_missing_key():
    """3 与 365 合法;缺键取缺省 7。"""
    assert Settings.from_dict({"taskRetentionDays": 3}).task_retention_days == 3
    assert Settings.from_dict({"taskRetentionDays": 365}).task_retention_days == 365
    assert Settings.from_dict({"port": 1234}).task_retention_days == 7


def test_proxy_defaults_and_roundtrip(_settings_dir):
    """代理缺省为自动检测；手动地址落盘时归一化成带协议的写法。"""
    assert Settings().proxy_mode == "auto"
    assert Settings().to_dict()["proxyMode"] == "auto"
    assert Settings().to_dict()["proxyUrl"] == ""

    save_settings(Settings(proxy_mode="manual", proxy_url="127.0.0.1:7890"))
    loaded = load_settings()
    assert loaded.proxy_mode == "manual"
    assert loaded.proxy_url == "http://127.0.0.1:7890"


def test_proxy_values_are_validated():
    """模式只能是三个值；手动模式必须有合法地址。"""
    for bad in (
        {"proxyMode": "socks"},
        {"proxyMode": 1},
        {"proxyMode": "manual", "proxyUrl": ""},
        {"proxyUrl": "socks5://127.0.0.1:7891"},
        {"proxyUrl": 9},
    ):
        with pytest.raises(SettingsError):
            Settings.from_dict(bad)
    assert Settings.from_dict({"proxyMode": "off"}).proxy_mode == "off"


def test_unknown_keys_ignored_future_proof():
    """未知键忽略(未来版本加字段,旧工具不炸);缺键取缺省。"""
    s = Settings.from_dict({"port": 2000, "futureFlag": {"x": 1}})
    assert s.port == 2000
    assert s.lan_enabled is False
