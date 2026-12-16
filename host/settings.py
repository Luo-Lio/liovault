"""服务设置 ``settings.json``。

设置是**主机属性**,不是库属性:落在平台用户数据目录(与默认库根同级,
``%LOCALAPPDATA%/dmm-story-vault/settings.json``),不进库。缺省文件不存在
是正常状态(全部取内置缺省);文件损坏 → :class:`SettingsError`,**绝不
静默覆盖**。字段向后兼容:未知键忽略(给未来版本留余地),已知键取值
非法 → 报错(不让坏值悄悄变缺省)。

范围(2026-10-25 与用户定的口径):

- ``port``:只读服务监听端口,缺省 10721;
- ``lanEnabled``:局域网开关,缺省关(只绑回环);
- ``lanAddress``:局域网绑定地址,缺省 ``0.0.0.0``(全部网卡),可改为
  本机某个具体网卡地址;
- ``downloadWorkers``:下载并发数,缺省 16(范围 1-32);
- ``taskRetentionDays``:任务记录保留天数,缺省 7(范围 3-365);
- ``proxyMode``:程序更新与插件更新的代理模式,``auto``(缺省,读系统代理)、
  ``manual``(用 ``proxyUrl``)或 ``off``(直连);
- ``proxyUrl``:手动代理地址,``http://host:port`` 或省略协议;
- ``libraryRoot``:库根路径(空串 = 用默认)。**只读**:库位置只能通过
  ``/api/library/*`` 的迁移/接管流程修改,``POST /api/settings`` 会明确拒绝;
- ``storageRoot``:存储根(资源库、清单、缓存、报告、插件与更新的父目录;
  空串 = 尚未选择,首次启动向导或 ``serve --storage`` 会写入)。同样只读,
  ``POST /api/settings`` 拒绝直接修改。

程序更新源是构建常量,见 :data:`core.identity.REPOSITORY`,不在设置里。
旧版本文件里的 ``keepGenerations`` 仍会被忽略(未知键忽略),不再对外暴露。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from core.fsutil import atomic_write_json
from core.netproxy import normalize_proxy
from core.paths import APP_DIR_NAME

#: 设置文件名。
SETTINGS_NAME = "settings.json"

#: 只读服务缺省端口(用户指定)。
DEFAULT_PORT = 10721

#: 端口合法范围(0 = 系统分配,仅测试用)。
MIN_PORT = 0
MAX_PORT = 65535

#: 下载并发数缺省值与合法范围。实测三款游戏 CDN 的拐点在 8-32 之间,
#: 上限压到 32,避免把连接数开到官方开始降速的区间。
DEFAULT_DOWNLOAD_WORKERS = 16
MIN_DOWNLOAD_WORKERS = 1
MAX_DOWNLOAD_WORKERS = 32

#: 任务记录保留天数:缺省 7 天,允许 3-365 天。3 天覆盖一次周末排查,
#: 365 天是上限,再长只会让历史文件无意义地增长。
DEFAULT_TASK_RETENTION_DAYS = 7
MIN_TASK_RETENTION_DAYS = 3
MAX_TASK_RETENTION_DAYS = 365

#: 更新代理模式:auto 读系统代理,manual 用 proxyUrl,off 直连。
PROXY_MODES = ("auto", "manual", "off")
DEFAULT_PROXY_MODE = "auto"


class SettingsError(RuntimeError):
    """设置文件存在但读不出合法内容(损坏/字段非法)。"""


@dataclass
class Settings:
    """服务设置的可变快照。

    Attributes:
        port: 只读服务监听端口。
        lan_enabled: 局域网开关(关 = 只绑 127.0.0.1)。
        lan_address: 局域网绑定地址;``0.0.0.0`` = 全部网卡。
        download_workers: 下载并发数(1-32)。
        task_retention_days: 任务记录保留天数(3-365)。
        library_root: 库根路径字符串;空串 = 用 :func:`default_library_path`。
            只能由存储迁移/接管流程写入。
        storage_root: 存储根字符串;空串 = 尚未选择。资源库、清单、缓存、
            报告、插件与更新都放在它下面,只能由首次启动向导或 CLI 写入。
        proxy_mode: 更新代理模式(``auto``/``manual``/``off``)。
        proxy_url: 手动代理地址;``manual`` 模式下必填。
    """

    port: int = DEFAULT_PORT
    lan_enabled: bool = False
    lan_address: str = "0.0.0.0"
    download_workers: int = DEFAULT_DOWNLOAD_WORKERS
    library_root: str = ""
    task_retention_days: int = DEFAULT_TASK_RETENTION_DAYS
    storage_root: str = ""
    proxy_mode: str = DEFAULT_PROXY_MODE
    proxy_url: str = ""

    def to_dict(self) -> dict:
        """转成落盘 JSON 文档。

        Returns:
            dict: 全部已知键(schema 1)。

        复杂度:
            时间/空间 O(1)。
        """
        return {
            "schema": 1,
            "port": self.port,
            "lanEnabled": self.lan_enabled,
            "lanAddress": self.lan_address,
            "downloadWorkers": self.download_workers,
            "taskRetentionDays": self.task_retention_days,
            "libraryRoot": self.library_root,
            "storageRoot": self.storage_root,
            "proxyMode": self.proxy_mode,
            "proxyUrl": self.proxy_url,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        """从 JSON 文档构造(未知键忽略,已知键非法 → :class:`SettingsError`)。

        Args:
            data: 读自文件的 JSON 对象。

        Returns:
            Settings: 归一后的设置。

        Raises:
            SettingsError: 字段类型或取值非法。

        复杂度:
            时间/空间 O(1)。
        """
        base = cls()
        if not isinstance(data, dict):
            raise SettingsError("settings.json 不是 JSON 对象")
        if "schema" in data and data["schema"] != 1:
            raise SettingsError(f"settings.json schema={data['schema']!r} 不认识")
        port = data.get("port", base.port)
        if isinstance(port, bool) or not isinstance(port, int) or not MIN_PORT <= port <= MAX_PORT:
            raise SettingsError(f"port={port!r} 必须是 0-65535 的整数")
        lan_enabled = data.get("lanEnabled", base.lan_enabled)
        if not isinstance(lan_enabled, bool):
            raise SettingsError(f"lanEnabled={lan_enabled!r} 必须是布尔值")
        lan_address = data.get("lanAddress", base.lan_address)
        if not isinstance(lan_address, str) or not lan_address:
            raise SettingsError(f"lanAddress={lan_address!r} 必须是非空字符串")
        workers = data.get("downloadWorkers", base.download_workers)
        if (
            isinstance(workers, bool)
            or not isinstance(workers, int)
            or not MIN_DOWNLOAD_WORKERS <= workers <= MAX_DOWNLOAD_WORKERS
        ):
            raise SettingsError(
                f"downloadWorkers={workers!r} 必须是 {MIN_DOWNLOAD_WORKERS}-{MAX_DOWNLOAD_WORKERS} 的整数"
            )
        retention = data.get("taskRetentionDays", base.task_retention_days)
        if (
            isinstance(retention, bool)
            or not isinstance(retention, int)
            or not MIN_TASK_RETENTION_DAYS <= retention <= MAX_TASK_RETENTION_DAYS
        ):
            raise SettingsError(
                f"taskRetentionDays={retention!r} 必须是 "
                f"{MIN_TASK_RETENTION_DAYS}-{MAX_TASK_RETENTION_DAYS} 的整数"
            )
        library_root = data.get("libraryRoot", base.library_root)
        if not isinstance(library_root, str):
            raise SettingsError(f"libraryRoot={library_root!r} 必须是字符串")
        storage_root = data.get("storageRoot", base.storage_root)
        if not isinstance(storage_root, str):
            raise SettingsError(f"storageRoot={storage_root!r} 必须是字符串")
        if storage_root:
            storage_path = Path(storage_root).expanduser()
            if not storage_path.is_absolute():
                raise SettingsError(f"storageRoot={storage_root!r} 必须是绝对路径")
            storage_root = str(storage_path)
        proxy_mode = data.get("proxyMode", base.proxy_mode)
        if proxy_mode not in PROXY_MODES:
            raise SettingsError(
                f"proxyMode={proxy_mode!r} 必须是 auto、manual 或 off"
            )
        proxy_url = data.get("proxyUrl", base.proxy_url)
        if not isinstance(proxy_url, str):
            raise SettingsError(f"proxyUrl={proxy_url!r} 必须是字符串")
        try:
            proxy_url = normalize_proxy(proxy_url)
        except ValueError as exc:
            raise SettingsError(f"proxyUrl={proxy_url!r} 不合法：{exc}") from None
        if proxy_mode == "manual" and not proxy_url:
            raise SettingsError("proxyMode=manual 时必须填写 proxyUrl")
        return cls(
            port=port,
            lan_enabled=lan_enabled,
            lan_address=lan_address,
            download_workers=workers,
            library_root=library_root,
            task_retention_days=retention,
            storage_root=storage_root,
            proxy_mode=proxy_mode,
            proxy_url=proxy_url,
        )


def settings_path() -> Path:
    """返回设置文件路径(平台用户数据目录下;**不创建目录**)。

    Returns:
        Path: ``<用户数据>/dmm-story-vault/settings.json``。

    复杂度:
        时间/空间 O(1)。
    """
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        root = Path(os.environ["LOCALAPPDATA"]) / APP_DIR_NAME
    else:
        root = Path.home() / ".local" / "share" / APP_DIR_NAME
    return root / SETTINGS_NAME


def load_settings() -> Settings:
    """读设置;文件不存在 → 全部缺省(不写盘)。

    Returns:
        Settings: 当前设置。

    Raises:
        SettingsError: 文件损坏或字段非法。

    复杂度:
        时间 O(文件大小),空间 O(1)。
    """
    path = settings_path()
    if not path.is_file():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SettingsError(f"{path} 无法解析({exc});请人工检查或删除该文件。") from exc
    return Settings.from_dict(raw)


def save_settings(settings: Settings) -> Path:
    """原子落盘设置(同目录唯一临时文件 + ``os.replace``)。

    Args:
        settings: 要保存的设置。

    Returns:
        Path: 实际写入的文件路径。

    Raises:
        OSError: 目录创建或写入失败。
        SettingsError: 设置对象本身非法(防调用方绕过 from_dict 造坏值)。

    复杂度:
        时间/空间 O(1)。
    """
    # 复用 from_dict 的校验:确保落盘的一定是能读回来的。
    checked = Settings.from_dict(settings.to_dict())
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, checked.to_dict())
    return path
