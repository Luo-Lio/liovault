"""构建身份公钥用例(构建身份)。

覆盖:公钥解码为 32 字节、指纹与公钥一致、非法 base64 与错误长度显式报错。
"""

import base64
import hashlib
from pathlib import Path

import pytest

from core.identity import (
    ISSUES_URL,
    KEY_ID,
    PLUGIN_INDEX_URL,
    PLUGIN_KEY_ID,
    PLUGIN_PUBLIC_KEY,
    PLUGIN_REPOSITORY,
    PUBLIC_KEY,
    REPOSITORY,
    REPOSITORY_URL,
    plugin_public_key_bytes,
    public_key_bytes,
)


def test_public_key_decodes_to_32_bytes():
    """常量必须是可解码的 32 字节,且重新编码后与原文一致。"""
    raw = public_key_bytes()
    assert len(raw) == 32
    assert base64.b64encode(raw).decode("ascii") == PUBLIC_KEY


def test_key_id_matches_public_key():
    """指纹由公钥 SHA-256 前 16 位派生,防止替换公钥时漏改指纹。"""
    digest = hashlib.sha256(public_key_bytes()).hexdigest()[:16]
    assert "ed25519:" + digest == KEY_ID


def test_repository_and_issues_url_share_one_constant():
    """仓库主页与反馈地址都由 REPOSITORY 派生,不另写一份地址。"""
    assert REPOSITORY == "Luo-Lio/liovault"
    assert REPOSITORY_URL == "https://github.com/" + REPOSITORY
    assert ISSUES_URL == REPOSITORY_URL + "/issues"


def test_plugin_repository_uses_dedicated_release_tag_and_key():
    assert PLUGIN_REPOSITORY == "Luo-Lio/liovault-plugins"
    assert PLUGIN_REPOSITORY != REPOSITORY
    assert (
        f"https://github.com/{PLUGIN_REPOSITORY}/releases/download/plugins/plugins.json"
    ) == PLUGIN_INDEX_URL
    assert PLUGIN_PUBLIC_KEY == PUBLIC_KEY
    assert PLUGIN_KEY_ID == KEY_ID
    assert plugin_public_key_bytes() == public_key_bytes()


def test_viewer_feedback_uses_same_repository():
    """主页反馈地址必须跟随 core.identity.REPOSITORY,不能各写各的。"""
    home = (Path(__file__).resolve().parents[2] / "viewer" / "app" / "home.js").read_text(
        encoding="utf-8"
    )
    assert f'var REPOSITORY = "{REPOSITORY}"' in home
    assert 'var ISSUES_URL = "https://github.com/" + REPOSITORY + "/issues";' in home


@pytest.mark.parametrize(
    "value",
    ["", "not base64!!", base64.b64encode(b"short").decode("ascii")],
)
def test_invalid_public_key_raises(monkeypatch, value):
    """空值、非法 base64 与长度不符都报 :class:`ValueError`。"""
    monkeypatch.setattr("core.identity.PUBLIC_KEY", value)
    with pytest.raises(ValueError):
        public_key_bytes()
