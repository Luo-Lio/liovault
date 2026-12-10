"""从 GitHub Releases 读取并校验程序更新。

流程固定为四步:

1. 读 ``/repos/<owner>/<repo>/releases/latest``;
2. 下载 ``liovault-update.json`` 与 ``liovault-update.json.sig``;
3. 用项目公钥验签,再严格解析清单;
4. 按清单里的文件名到同一 Release 的资产列表找下载地址,大小必须一致。

清单里的 SHA-256 是下载后的最终校验依据;GitHub 的 ``digest`` 字段不作替代,
因为旧版本 Release 可能没有该字段。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote, urlsplit

from core.update.release import (
    MANIFEST_ASSET_NAME,
    SIGNATURE_ASSET_NAME,
    ReleaseCandidate,
    ReleaseError,
    parse_release_manifest,
    verify_manifest_signature,
)

#: GitHub API 根地址;测试可显式传入完整 API 地址。
GITHUB_API_ROOT = "https://api.github.com"

#: API 响应最大字节数;发布列表正常远小于此值。
_MAX_API_BYTES = 4 * 1024 * 1024

#: 清单与签名资产的读取上限。
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_SIGNATURE_BYTES = 16 * 1024

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def validate_repo(repo: str) -> str:
    """校验并归一 ``owner/repo`` 形式的更新源。

    Args:
        repo: 仓库标识。

    Returns:
        str: 去空白后的仓库标识。

    Raises:
        ReleaseError: 为空、带协议或路径层级不对。

    复杂度:
        时间/空间 O(repo 长度)。
    """
    if not isinstance(repo, str):
        raise ReleaseError("更新源必须是 owner/repo 形式的字符串")
    text = repo.strip()
    if not text:
        raise ReleaseError("尚未配置更新源")
    if _REPO_RE.fullmatch(text) is None:
        raise ReleaseError("更新源必须是 owner/repo,不能带协议、空格或多级路径")
    owner, name = text.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ReleaseError("更新源不能是 . 或 ..")
    return text


def _open_bytes(opener: Any, request: urllib.request.Request, *, timeout: float, limit: int) -> bytes:
    """读取一个受限长度的响应体,并把网络异常转成可读错误。"""
    try:
        try:
            response = opener.open(request, timeout=timeout)
        except TypeError:
            # 测试替身可能只接受 Request 一个参数。
            response = opener.open(request)
        with response:
            data = response.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise ReleaseError(f"GitHub 返回 HTTP {exc.code}: {exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or str(exc)
        raise ReleaseError(f"无法连接 GitHub: {reason}") from exc
    if len(data) > limit:
        raise ReleaseError("GitHub 响应超过允许的大小")
    return data


def _https_asset_url(value: Any, name: str) -> str:
    """校验 Release 资产地址:必须是 HTTPS。"""
    if not isinstance(value, str) or not value:
        raise ReleaseError(f"发布资产 {name!r} 缺少下载地址")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ReleaseError(f"发布资产 {name!r} 的下载地址不是 HTTPS")
    return value


def _asset_index(assets: Any) -> dict[str, Mapping[str, Any]]:
    """把 GitHub 资产列表整理成按文件名索引的映射(重名拒绝)。"""
    if not isinstance(assets, list):
        raise ReleaseError("GitHub Release 的 assets 不是数组")
    result: dict[str, Mapping[str, Any]] = {}
    for raw in assets:
        if not isinstance(raw, Mapping):
            continue
        name = raw.get("name")
        if not isinstance(name, str) or not name:
            continue
        if name in result:
            raise ReleaseError(f"发布里存在重名资产: {name}")
        result[name] = raw
    return result


def fetch_latest_release(
    repo: str,
    opener: Any,
    *,
    public_key: bytes | None = None,
    user_agent: str = "LioVault",
    timeout: float = 20.0,
    api_root: str = GITHUB_API_ROOT,
    require_signature: bool = True,
    verifier: Callable[..., None] | None = None,
) -> ReleaseCandidate:
    """读取并校验最新 Release。

    Args:
        repo: ``owner/repo``。
        opener: 提供 ``open(Request)`` 的 urllib opener(测试可注入离线替身)。
        public_key: 可注入的签名公钥;``None`` 用项目内置公钥。
        user_agent: GitHub API 要求的 User-Agent。
        timeout: 单次 HTTP 请求超时秒数。
        api_root: API 根地址;测试可指向假服务。
        require_signature: 是否强制要求签名。生产调用保持默认 ``True``。
        verifier: 可注入的验签函数,签名与 :func:`verify_manifest_signature` 相同。

    Returns:
        ReleaseCandidate: 已验签、已解析、资产地址已核对的候选版本。

    Raises:
        ReleaseError: 更新源非法、网络失败、缺少清单或签名、验签失败、
            清单与 Release 不一致、资产缺失。

    复杂度:
        时间 O(API 响应 + 清单大小),空间同阶。
    """
    repository = validate_repo(repo)
    api_url = f"{api_root.rstrip('/')}/repos/{repository}/releases/latest"
    request = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": user_agent,
        },
        method="GET",
    )
    raw_release = _open_bytes(opener, request, timeout=timeout, limit=_MAX_API_BYTES)
    try:
        release_doc = json.loads(raw_release.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReleaseError(f"GitHub Release 不是合法 JSON: {exc}") from exc
    if not isinstance(release_doc, Mapping):
        raise ReleaseError("GitHub Release 顶层不是对象")
    if release_doc.get("draft") is True:
        raise ReleaseError("最新 Release 仍是草稿")

    tag = release_doc.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        raise ReleaseError("GitHub Release 缺少 tag_name")
    html_url = release_doc.get("html_url")
    html_url = html_url if isinstance(html_url, str) else ""
    published_at = release_doc.get("published_at")
    published_at = published_at if isinstance(published_at, str) else ""

    assets = _asset_index(release_doc.get("assets"))
    manifest_asset = assets.get(MANIFEST_ASSET_NAME)
    if manifest_asset is None:
        raise ReleaseError(f"发布里缺少 {MANIFEST_ASSET_NAME},无法确认更新内容")
    signature_asset = assets.get(SIGNATURE_ASSET_NAME)
    if require_signature and signature_asset is None:
        raise ReleaseError(f"发布里缺少 {SIGNATURE_ASSET_NAME},拒绝未签名的程序更新")

    manifest_url = _https_asset_url(manifest_asset.get("browser_download_url"), MANIFEST_ASSET_NAME)
    manifest_request = urllib.request.Request(
        manifest_url, headers={"Accept": "application/json", "User-Agent": user_agent}, method="GET"
    )
    manifest_raw = _open_bytes(
        opener, manifest_request, timeout=timeout, limit=_MAX_MANIFEST_BYTES
    )

    if require_signature:
        assert signature_asset is not None
        signature_text = _open_bytes(
            opener,
            urllib.request.Request(
                _https_asset_url(signature_asset.get("browser_download_url"), SIGNATURE_ASSET_NAME),
                headers={"Accept": "text/plain", "User-Agent": user_agent},
                method="GET",
            ),
            timeout=timeout,
            limit=_MAX_SIGNATURE_BYTES,
        ).decode("utf-8", errors="strict")
        check = verifier or verify_manifest_signature
        check(manifest_raw, signature_text, public_key=public_key)

    release = parse_release_manifest(manifest_raw)
    from core.version import normalize_version

    if normalize_version(tag) != release.version:
        raise ReleaseError(
            f"Release tag {tag!r} 与更新清单版本 {release.version!r} 不一致"
        )
    if release.key_id:
        from core import identity

        if public_key is None and release.key_id != identity.KEY_ID:
            raise ReleaseError(
                f"更新清单要求公钥 {release.key_id!r},当前程序内置 {identity.KEY_ID!r}"
            )

    asset_urls: dict[str, str] = {}
    for kind, asset in release.assets.items():
        raw_asset = assets.get(asset.name)
        if raw_asset is None:
            raise ReleaseError(f"发布里缺少清单声明的程序包: {asset.name}")
        url = _https_asset_url(raw_asset.get("browser_download_url"), asset.name)
        github_size = raw_asset.get("size")
        if (
            isinstance(github_size, int)
            and not isinstance(github_size, bool)
            and github_size != asset.size
        ):
            raise ReleaseError(
                f"程序包 {asset.name} 的大小与更新清单不一致: "
                f"GitHub {github_size},清单 {asset.size}"
            )
        asset_urls[kind] = url

    return ReleaseCandidate(
        release=release,
        tag=tag,
        html_url=html_url,
        published_at=published_at or release.published_at,
        asset_urls=asset_urls,
    )


def fetch_release_by_tag(
    repo: str,
    tag: str,
    opener: Any,
    *,
    public_key: bytes | None = None,
    user_agent: str = "LioVault",
    timeout: float = 20.0,
    api_root: str = GITHUB_API_ROOT,
    require_signature: bool = True,
    verifier: Callable[..., None] | None = None,
) -> ReleaseCandidate:
    """读取指定 tag 对应的 Release,不回退到 latest。

    Args:
        repo: ``owner/repo``。
        tag: GitHub Release 的精确 tag 名。
        opener: 提供 ``open(Request)`` 的 urllib opener(测试可注入离线替身)。
        public_key: 可注入的签名公钥;``None`` 用项目内置公钥。
        user_agent: GitHub API 要求的 User-Agent。
        timeout: 单次 HTTP 请求超时秒数。
        api_root: API 根地址;测试可指向假服务。
        require_signature: 是否强制要求签名。生产调用保持默认 ``True``。
        verifier: 可注入的验签函数,签名与 :func:`verify_manifest_signature` 相同。

    Returns:
        ReleaseCandidate: 已验签、已解析、资产地址与大小均已核对的候选版本。

    Raises:
        ReleaseError: tag 非法、网络失败、Release 不匹配、签名或清单无效、
            内置 keyId 不匹配,或 GitHub 资产缺失及大小不符。

    复杂度:
        时间 O(API 响应 + 清单大小),空间同阶。
    """
    repository = validate_repo(repo)
    if not isinstance(tag, str) or not tag or tag != tag.strip():
        raise ReleaseError("Release tag 必须是非空且不带首尾空白的字符串")

    api_url = (
        f"{api_root.rstrip('/')}/repos/{repository}/releases/tags/{quote(tag, safe='')}"
    )
    request = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": user_agent,
        },
        method="GET",
    )
    raw_release = _open_bytes(opener, request, timeout=timeout, limit=_MAX_API_BYTES)
    try:
        release_doc = json.loads(raw_release.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReleaseError(f"GitHub Release 不是合法 JSON: {exc}") from exc
    if not isinstance(release_doc, Mapping):
        raise ReleaseError("GitHub Release 顶层不是对象")
    if release_doc.get("draft") is True:
        raise ReleaseError("指定 Release 仍是草稿")

    release_tag = release_doc.get("tag_name")
    if not isinstance(release_tag, str) or release_tag != tag:
        raise ReleaseError(
            f"GitHub 返回的 tag_name {release_tag!r} 与请求 tag {tag!r} 不一致"
        )
    html_url = release_doc.get("html_url")
    html_url = html_url if isinstance(html_url, str) else ""
    published_at = release_doc.get("published_at")
    published_at = published_at if isinstance(published_at, str) else ""

    assets = _asset_index(release_doc.get("assets"))
    manifest_asset = assets.get(MANIFEST_ASSET_NAME)
    if manifest_asset is None:
        raise ReleaseError(f"发布里缺少 {MANIFEST_ASSET_NAME},无法确认更新内容")
    signature_asset = assets.get(SIGNATURE_ASSET_NAME)
    if require_signature and signature_asset is None:
        raise ReleaseError(f"发布里缺少 {SIGNATURE_ASSET_NAME},拒绝未签名的程序更新")

    manifest_url = _https_asset_url(manifest_asset.get("browser_download_url"), MANIFEST_ASSET_NAME)
    manifest_raw = _open_bytes(
        opener,
        urllib.request.Request(
            manifest_url,
            headers={"Accept": "application/json", "User-Agent": user_agent},
            method="GET",
        ),
        timeout=timeout,
        limit=_MAX_MANIFEST_BYTES,
    )

    if require_signature:
        assert signature_asset is not None
        try:
            signature_text = _open_bytes(
                opener,
                urllib.request.Request(
                    _https_asset_url(
                        signature_asset.get("browser_download_url"), SIGNATURE_ASSET_NAME
                    ),
                    headers={"Accept": "text/plain", "User-Agent": user_agent},
                    method="GET",
                ),
                timeout=timeout,
                limit=_MAX_SIGNATURE_BYTES,
            ).decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ReleaseError("GitHub 更新签名不是合法 UTF-8 文本") from exc
        check = verifier or verify_manifest_signature
        check(manifest_raw, signature_text, public_key=public_key)

    release = parse_release_manifest(manifest_raw)
    from core import identity
    from core.version import normalize_version

    if normalize_version(tag) != release.version:
        raise ReleaseError(
            f"Release tag {tag!r} 与更新清单版本 {release.version!r} 不一致"
        )
    if release.key_id != identity.KEY_ID:
        raise ReleaseError(
            f"更新清单 keyId {release.key_id!r} 与当前程序内置 {identity.KEY_ID!r} 不一致"
        )

    asset_urls: dict[str, str] = {}
    for kind, asset in release.assets.items():
        raw_asset = assets.get(asset.name)
        if raw_asset is None:
            raise ReleaseError(f"发布里缺少清单声明的程序包: {asset.name}")
        url = _https_asset_url(raw_asset.get("browser_download_url"), asset.name)
        github_size = raw_asset.get("size")
        if isinstance(github_size, bool) or not isinstance(github_size, int):
            raise ReleaseError(f"程序包 {asset.name} 缺少有效的 GitHub 整数大小")
        if github_size != asset.size:
            raise ReleaseError(
                f"程序包 {asset.name} 的大小与更新清单不一致: "
                f"GitHub {github_size},清单 {asset.size}"
            )
        asset_urls[kind] = url

    return ReleaseCandidate(
        release=release,
        tag=release_tag,
        html_url=html_url,
        published_at=published_at or release.published_at,
        asset_urls=asset_urls,
    )
