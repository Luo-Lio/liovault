"""更新清单的解析与 Ed25519 签名校验。

更新清单是 GitHub Release 里的 ``liovault-update.json`` 资产,签名放在
``liovault-update.json.sig``(base64 文本)。清单本身只描述版本、发布说明与
两个平台资产的文件名、大小与 SHA-256;真正的下载地址仍从 GitHub Release 的
资产列表取,不信任清单里的任意 URL。
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core import identity
from core.version import normalize_version, parse_version

#: 更新清单格式版本。
MANIFEST_SCHEMA = 1

#: 清单资产名与签名资产名。
MANIFEST_ASSET_NAME = "liovault-update.json"
SIGNATURE_ASSET_NAME = "liovault-update.json.sig"

#: 发布说明最大长度;超出时拒绝,避免把整篇网页塞进状态文档。
MAX_NOTES_CHARS = 20000

#: 单个程序包允许的最大字节数(16 GiB);防止坏清单让下载器写满磁盘。
MAX_ASSET_BYTES = 16 * 1024 ** 3

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ASSET_KINDS = ("source", "frozen")


class ReleaseError(ValueError):
    """更新清单、签名或 GitHub 发布信息不合法。"""


@dataclass(frozen=True)
class UpdateAsset:
    """更新包的一个平台资产。

    Attributes:
        name: 资产文件名(不含路径)。
        sha256: 小写十六进制 SHA-256。
        size: 字节数。
    """

    name: str
    sha256: str
    size: int


@dataclass(frozen=True)
class UpdateRelease:
    """校验通过的更新清单。

    Attributes:
        version: 归一后的版本号(无前导 ``v``)。
        notes: 发布说明纯文本。
        published_at: 发布时间字符串;清单未声明时为空串。
        destructive: 是否属于破坏性更新。
        min_version: 允许升级的最低当前版本;空串表示不限制。
        assets: 平台键(``source``/``frozen``)到资产的映射。
        key_id: 清单声明的签名公钥指纹;未声明时为空串。
    """

    version: str
    notes: str
    published_at: str
    destructive: bool
    min_version: str
    assets: dict[str, UpdateAsset]
    key_id: str

    def asset(self, kind: str) -> UpdateAsset:
        """取指定平台的资产。

        Args:
            kind: ``source`` 或 ``frozen``。

        Returns:
            UpdateAsset: 对应资产。

        Raises:
            ReleaseError: 清单没有该平台资产。

        复杂度:
            时间/空间 O(1)。
        """
        asset = self.assets.get(kind)
        if asset is None:
            raise ReleaseError(f"这次发布没有提供 {kind} 程序包")
        return asset


@dataclass(frozen=True)
class ReleaseCandidate:
    """GitHub Release 与更新清单的组合结果。

    Attributes:
        release: 校验通过的更新清单。
        tag: Release 的原始 tag。
        html_url: Release 页面地址。
        published_at: GitHub API 的发布时间;缺失时回落清单值。
        asset_urls: 平台键到下载地址的映射。
    """

    release: UpdateRelease
    tag: str
    html_url: str
    published_at: str
    asset_urls: dict[str, str]

    def download_url(self, kind: str) -> str:
        """取指定平台的下载地址。

        Args:
            kind: ``source`` 或 ``frozen``。

        Returns:
            str: HTTPS 下载地址。

        Raises:
            ReleaseError: 该平台没有对应资产。

        复杂度:
            时间/空间 O(1)。
        """
        self.release.asset(kind)
        url = self.asset_urls.get(kind)
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ReleaseError(f"这次发布的 {kind} 程序包没有 HTTPS 下载地址")
        return url

    def asset(self, kind: str) -> UpdateAsset:
        """取指定平台资产(便捷方法)。"""
        return self.release.asset(kind)


def _text(value: Any, field: str, *, allow_empty: bool = False) -> str:
    """读取字符串字段并给出可读错误。"""
    if not isinstance(value, str):
        raise ReleaseError(f"更新清单的 {field} 必须是字符串")
    text = value.strip()
    if not allow_empty and not text:
        raise ReleaseError(f"更新清单的 {field} 不能为空")
    return text


def _parse_asset(value: Any, field: str) -> UpdateAsset:
    """校验一个平台资产。"""
    if not isinstance(value, Mapping):
        raise ReleaseError(f"更新清单的 {field} 必须是对象")
    name = _text(value.get("name"), f"{field}.name")
    if name in (".", "..") or "/" in name or "\\" in name:
        raise ReleaseError(f"更新清单的 {field}.name 必须是文件名,不能带路径")
    sha256 = _text(value.get("sha256"), f"{field}.sha256").lower()
    if _SHA256_RE.fullmatch(sha256) is None:
        raise ReleaseError(f"更新清单的 {field}.sha256 必须是 64 位小写十六进制")
    size = value.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_ASSET_BYTES:
        raise ReleaseError(f"更新清单的 {field}.size 必须是 0 到 {MAX_ASSET_BYTES} 之间的整数")
    return UpdateAsset(name=name, sha256=sha256, size=size)


def parse_release_manifest(raw: bytes) -> UpdateRelease:
    """解析并严格校验更新清单字节。

    Args:
        raw: ``liovault-update.json`` 的原始字节。

    Returns:
        UpdateRelease: 校验通过的清单。

    Raises:
        ReleaseError: JSON 非法、schema 不认识、字段缺失或取值越界。

    复杂度:
        时间/空间 O(清单大小)。
    """
    import json

    if not isinstance(raw, bytes):
        raise ReleaseError("更新清单必须是字节")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReleaseError(f"更新清单不是合法 JSON: {exc}") from exc
    if not isinstance(doc, Mapping):
        raise ReleaseError("更新清单顶层必须是 JSON 对象")
    if doc.get("schema") != MANIFEST_SCHEMA:
        raise ReleaseError(
            f"更新清单 schema={doc.get('schema')!r} 与当前程序不兼容(需要 {MANIFEST_SCHEMA})"
        )
    version = normalize_version(_text(doc.get("version"), "version"))
    try:
        parse_version(version)
    except ValueError as exc:
        raise ReleaseError(f"更新清单的 version 非法: {exc}") from exc

    notes = doc.get("notes", "")
    if not isinstance(notes, str):
        raise ReleaseError("更新清单的 notes 必须是字符串")
    if len(notes) > MAX_NOTES_CHARS:
        raise ReleaseError(f"更新清单的 notes 超过 {MAX_NOTES_CHARS} 个字符")

    published_at = doc.get("publishedAt", "")
    if not isinstance(published_at, str):
        raise ReleaseError("更新清单的 publishedAt 必须是字符串")

    destructive = doc.get("destructive", False)
    if not isinstance(destructive, bool):
        raise ReleaseError("更新清单的 destructive 必须是布尔值")

    min_version = doc.get("minVersion", "")
    if not isinstance(min_version, str):
        raise ReleaseError("更新清单的 minVersion 必须是字符串")
    min_version = normalize_version(min_version)
    if min_version:
        try:
            parse_version(min_version)
        except ValueError as exc:
            raise ReleaseError(f"更新清单的 minVersion 非法: {exc}") from exc

    key_id = doc.get("keyId", "")
    if not isinstance(key_id, str):
        raise ReleaseError("更新清单的 keyId 必须是字符串")

    assets_doc = doc.get("assets")
    if not isinstance(assets_doc, Mapping):
        raise ReleaseError("更新清单的 assets 必须是对象")
    unknown = sorted(set(assets_doc) - set(_ASSET_KINDS))
    if unknown:
        raise ReleaseError(f"更新清单的 assets 含未知平台: {unknown}")
    assets: dict[str, UpdateAsset] = {}
    for kind in _ASSET_KINDS:
        if kind in assets_doc:
            assets[kind] = _parse_asset(assets_doc[kind], f"assets.{kind}")
    if not assets:
        raise ReleaseError("更新清单必须至少声明 source 或 frozen 其中一个程序包")

    return UpdateRelease(
        version=version,
        notes=notes,
        published_at=published_at,
        destructive=destructive,
        min_version=min_version,
        assets=assets,
        key_id=key_id,
    )


def verify_manifest_signature(
    raw: bytes,
    signature: str | bytes,
    *,
    public_key: bytes | None = None,
) -> None:
    """校验更新清单的 Ed25519 签名。

    Args:
        raw: 清单原始字节(签名对象就是这些字节,不重新序列化)。
        signature: base64 文本或原始 64 字节签名。
        public_key: 可注入的公钥原始 32 字节;``None`` 时用项目内置公钥。

    Returns:
        None

    Raises:
        ReleaseError: 签名格式不对、公钥不合法或验签失败;``cryptography``
            不可用时也报错,不静默跳过。

    复杂度:
        时间 O(清单大小),空间 O(1)。
    """
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:  # pragma: no cover - 正常安装时可用
        raise ReleaseError("缺少 cryptography，无法校验更新签名") from exc

    if isinstance(signature, bytes):
        signature_bytes = signature
    else:
        try:
            signature_bytes = base64.b64decode(signature.strip(), validate=True)
        except (ValueError, TypeError) as exc:
            raise ReleaseError("更新签名不是合法的 base64") from exc
    if len(signature_bytes) != 64:
        raise ReleaseError(f"更新签名长度应为 64 字节,实际 {len(signature_bytes)}")

    if public_key is None:
        try:
            public_key = identity.public_key_bytes()
        except ValueError as exc:
            raise ReleaseError(f"内置更新公钥不可用: {exc}") from exc
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise ReleaseError("更新公钥必须是 32 字节")
    try:
        key = Ed25519PublicKey.from_public_bytes(public_key)
        key.verify(signature_bytes, raw)
    except InvalidSignature as exc:
        raise ReleaseError("更新清单签名不正确,拒绝使用这次发布") from exc
    except (TypeError, ValueError) as exc:
        raise ReleaseError(f"更新公钥无法用于验签: {exc}") from exc
