"""构建身份:随应用发布的公钥、项目名与仓库地址。

公钥用于校验构建清单签名;私钥不在仓库内,默认位置是 ``local/keys/``,
生成与轮换用 ``tools/gen_build_key.py``。复刻时按同一脚本生成自己的密钥,
替换本文件的 ``PUBLIC_KEY`` 与 ``KEY_ID`` 即可。

``REPOSITORY`` 同时用于程序更新源与主页反馈地址。普通用户不应在设置里改它;
复刻者改这一处并重新打包。
"""

from __future__ import annotations

import base64

#: 项目名;启动弹窗、关于页与签名清单共用。
PROJECT_NAME = "LioVault"

#: 项目仓库(GitHub 的 ``owner/repo``)。程序更新源与主页反馈地址共用这一处。
REPOSITORY = "Luo-Lio/liovault"

# 插件索引放在独立分发仓; 程序更新仍使用 REPOSITORY。
PLUGIN_REPOSITORY = "Luo-Lio/liovault-plugins"
PLUGIN_INDEX_URL = f"https://github.com/{PLUGIN_REPOSITORY}/releases/download/plugins/plugins.json"

#: 项目仓库主页。
REPOSITORY_URL = f"https://github.com/{REPOSITORY}"

#: 主页反馈地址。
ISSUES_URL = f"{REPOSITORY_URL}/issues"

#: Ed25519 公钥原始 32 字节的 base64(标准字母表,带填充)。
PUBLIC_KEY = "myapRDX1kw8iLxxfJhF7k2he+fDbSFtTFnU9Ta/5p4Y="

#: 公钥指纹:``ed25519:`` 加 SHA-256 十六进制前 16 位,用于日志与轮换。
KEY_ID = "ed25519:ed1a7d933783a4ed"

# 插件包默认复用程序发布钥匙; 以后拆库只改 PLUGIN_PUBLIC_KEY / PLUGIN_KEY_ID。
PLUGIN_PUBLIC_KEY = PUBLIC_KEY
PLUGIN_KEY_ID = KEY_ID


def public_key_bytes() -> bytes:
    """返回公钥原始字节,供签名校验使用。

    Returns:
        bytes: Ed25519 公钥的 32 字节原始表示。

    Raises:
        ValueError: 常量不是合法的 base64 或长度不为 32。

    复杂度:
        时间 O(1),空间 O(1)。
    """
    raw = base64.b64decode(PUBLIC_KEY, validate=True)
    if len(raw) != 32:
        raise ValueError(f"公钥长度应为 32 字节,实际 {len(raw)}")
    return raw


def plugin_public_key_bytes() -> bytes:
    """返回插件仓库 Ed25519 公钥原始 32 字节。"""
    raw = base64.b64decode(PLUGIN_PUBLIC_KEY, validate=True)
    if len(raw) != 32:
        raise ValueError(f"插件公钥长度应为 32 字节,实际 {len(raw)}")
    return raw
