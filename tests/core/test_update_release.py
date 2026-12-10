"""更新清单解析、签名校验与 GitHub Release 读取的单元测试。"""

from __future__ import annotations

import base64
import copy
import json
from urllib.parse import quote

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import core.update.github as github_update
from core import identity
from core.update.github import fetch_latest_release, validate_repo
from core.update.release import (
    MANIFEST_ASSET_NAME,
    SIGNATURE_ASSET_NAME,
    ReleaseError,
    parse_release_manifest,
    verify_manifest_signature,
)

MANIFEST = {
    "schema": 1,
    "version": "0.2.0",
    "notes": "新增更新中心。\n\n修复回滚。",
    "publishedAt": "2026-11-13T00:00:00Z",
    "destructive": True,
    "minVersion": "0.1.0",
    "keyId": "ed25519:test",
    "assets": {
        "source": {
            "name": "liovault-0.2.0-source.zip",
            "sha256": "a" * 64,
            "size": 1234,
        },
        "frozen": {
            "name": "dsv-0.2.0.exe",
            "sha256": "b" * 64,
            "size": 5678,
        },
    },
}


def _manifest_bytes(doc=None) -> bytes:
    return json.dumps(doc if doc is not None else MANIFEST, ensure_ascii=False).encode("utf-8")


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return private, public


def _sign(private, raw: bytes) -> str:
    return base64.b64encode(private.sign(raw)).decode("ascii")


class _Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            return self._body
        return self._body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, documents):
        self.documents = documents
        self.urls = []

    def open(self, request, timeout=None):
        url = getattr(request, "full_url", str(request))
        self.urls.append(url)
        if url not in self.documents:
            raise OSError(f"unexpected url: {url}")
        return _Response(self.documents[url])


def test_parse_manifest_keeps_notes_and_assets():
    release = parse_release_manifest(_manifest_bytes())
    assert release.version == "0.2.0"
    assert release.destructive is True
    assert release.min_version == "0.1.0"
    assert release.notes.startswith("新增更新中心")
    assert release.asset("source").size == 1234
    assert release.asset("frozen").sha256 == "b" * 64


@pytest.mark.parametrize(
    "doc",
    [
        {},
        {"schema": 2},
        {**MANIFEST, "version": "bad"},
        {**MANIFEST, "destructive": "yes"},
        {**MANIFEST, "assets": {}},
        {**MANIFEST, "assets": {"source": {"name": "../x.zip", "sha256": "a" * 64, "size": 1}}},
        {**MANIFEST, "assets": {"source": {"name": "x.zip", "sha256": "x", "size": 1}}},
        {**MANIFEST, "assets": {"source": {"name": "x.zip", "sha256": "a" * 64, "size": 0}}},
        {**MANIFEST, "assets": {"other": MANIFEST["assets"]["source"]}},
    ],
)
def test_parse_manifest_rejects_bad_documents(doc):
    with pytest.raises(ReleaseError):
        parse_release_manifest(_manifest_bytes(doc))


def test_signature_round_trip_and_tamper_detection():
    private, public = _keypair()
    raw = _manifest_bytes()
    signature = _sign(private, raw)
    verify_manifest_signature(raw, signature, public_key=public)
    with pytest.raises(ReleaseError):
        verify_manifest_signature(raw + b" ", signature, public_key=public)
    with pytest.raises(ReleaseError):
        verify_manifest_signature(raw, "not-base64", public_key=public)


def test_validate_repo_rejects_urls_and_extra_segments():
    assert validate_repo(" Luo-Lio/liovault ") == "Luo-Lio/liovault"
    for bad in ("", "https://github.com/a/b", "a", "a/b/c", "../x"):
        with pytest.raises(ReleaseError):
            validate_repo(bad)


def _github_documents(private, manifest=None, signature=None, tag="v0.2.0"):
    manifest_raw = _manifest_bytes(manifest)
    sig = signature if signature is not None else _sign(private, manifest_raw)
    release_doc = {
        "tag_name": tag,
        "html_url": "https://github.com/Luo-Lio/liovault/releases/tag/v0.2.0",
        "published_at": "2026-11-13T00:00:00Z",
        "assets": [
            {
                "name": MANIFEST_ASSET_NAME,
                "browser_download_url": "https://example.test/update.json",
                "size": len(manifest_raw),
            },
            {
                "name": SIGNATURE_ASSET_NAME,
                "browser_download_url": "https://example.test/update.sig",
                "size": len(sig),
            },
            {
                "name": "liovault-0.2.0-source.zip",
                "browser_download_url": "https://example.test/source.zip",
                "size": 1234,
            },
            {
                "name": "dsv-0.2.0.exe",
                "browser_download_url": "https://example.test/dsv.exe",
                "size": 5678,
            },
        ],
    }
    return {
        "https://api.test/repos/Luo-Lio/liovault/releases/latest": json.dumps(release_doc).encode(),
        "https://example.test/update.json": manifest_raw,
        "https://example.test/update.sig": sig.encode(),
    }


def _tag_manifest(**updates):
    manifest = copy.deepcopy(MANIFEST)
    manifest["keyId"] = identity.KEY_ID
    manifest.update(updates)
    return manifest


def _github_tag_documents(private, manifest=None, signature=None, tag="v0.2.0"):
    documents = _github_documents(private, manifest=manifest, signature=signature, tag=tag)
    latest_url = "https://api.test/repos/Luo-Lio/liovault/releases/latest"
    release_doc = json.loads(documents.pop(latest_url))
    tag_url = f"https://api.test/repos/Luo-Lio/liovault/releases/tags/{quote(tag, safe='')}"
    documents[tag_url] = json.dumps(release_doc).encode()
    return documents, tag_url


def _fetch_release_by_tag(*args, **kwargs):
    fetcher = getattr(github_update, "fetch_release_by_tag", None)
    assert callable(fetcher), "fetch_release_by_tag has not been implemented"
    return fetcher(*args, **kwargs)


def test_fetch_latest_release_verifies_and_resolves_assets():
    private, public = _keypair()
    opener = _Opener(_github_documents(private))
    candidate = fetch_latest_release(
        "Luo-Lio/liovault",
        opener,
        public_key=public,
        api_root="https://api.test",
    )
    assert candidate.release.version == "0.2.0"
    assert candidate.download_url("source") == "https://example.test/source.zip"
    assert candidate.asset("frozen").name == "dsv-0.2.0.exe"


def test_fetch_latest_release_rejects_bad_signature_and_tag_mismatch():
    private, public = _keypair()
    documents = _github_documents(private)
    documents["https://example.test/update.json"] += b" "
    with pytest.raises(ReleaseError):
        fetch_latest_release(
            "Luo-Lio/liovault", _Opener(documents), public_key=public, api_root="https://api.test"
        )

    documents = _github_documents(private, tag="v0.3.0")
    with pytest.raises(ReleaseError):
        fetch_latest_release(
            "Luo-Lio/liovault", _Opener(documents), public_key=public, api_root="https://api.test"
        )


def test_fetch_latest_release_requires_signature_asset():
    private, public = _keypair()
    documents = _github_documents(private)
    release_doc = json.loads(
        documents["https://api.test/repos/Luo-Lio/liovault/releases/latest"]
    )
    release_doc["assets"] = [
        item for item in release_doc["assets"] if item["name"] != SIGNATURE_ASSET_NAME
    ]
    documents["https://api.test/repos/Luo-Lio/liovault/releases/latest"] = json.dumps(
        release_doc
    ).encode()
    with pytest.raises(ReleaseError):
        fetch_latest_release(
            "Luo-Lio/liovault", _Opener(documents), public_key=public, api_root="https://api.test"
        )


def test_fetch_release_by_tag_verifies_signature_and_reads_only_exact_quoted_tag():
    private, public = _keypair()
    tag = "v0.2.0+build.1"
    manifest = _tag_manifest(version="0.2.0+build.1")
    manifest["assets"]["source"]["url"] = "https://untrusted.example/override.zip"
    documents, tag_url = _github_tag_documents(private, manifest=manifest, tag=tag)
    opener = _Opener(documents)

    candidate = _fetch_release_by_tag(
        "Luo-Lio/liovault",
        tag,
        opener,
        public_key=public,
        api_root="https://api.test",
    )

    assert tag_url == "https://api.test/repos/Luo-Lio/liovault/releases/tags/v0.2.0%2Bbuild.1"
    assert candidate.tag == tag
    assert candidate.release.version == "0.2.0+build.1"
    assert candidate.download_url("source") == "https://example.test/source.zip"
    assert opener.urls == [
        tag_url,
        "https://example.test/update.json",
        "https://example.test/update.sig",
    ]


def test_fetch_release_by_tag_rejects_manifest_version_mismatch():
    private, public = _keypair()
    documents, _ = _github_tag_documents(private, manifest=_tag_manifest(), tag="v0.3.0")

    with pytest.raises(ReleaseError, match=r"tag .* 与更新清单版本"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault",
            "v0.3.0",
            _Opener(documents),
            public_key=public,
            api_root="https://api.test",
        )


def test_fetch_release_by_tag_rejects_release_with_another_tag_or_draft():
    private, public = _keypair()
    documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
    release_doc = json.loads(documents[tag_url])
    release_doc["tag_name"] = "v0.3.0"
    documents[tag_url] = json.dumps(release_doc).encode()
    with pytest.raises(ReleaseError, match="返回的 tag_name"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", _Opener(documents), public_key=public, api_root="https://api.test"
        )

    release_doc["tag_name"] = "v0.2.0"
    release_doc["draft"] = True
    documents[tag_url] = json.dumps(release_doc).encode()
    with pytest.raises(ReleaseError, match="草稿"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", _Opener(documents), public_key=public, api_root="https://api.test"
        )


@pytest.mark.parametrize("failure", ["manifest", "signature", "bad-signature"])
def test_fetch_release_by_tag_rejects_missing_or_invalid_signature_inputs(failure):
    private, public = _keypair()
    documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
    release_doc = json.loads(documents[tag_url])
    if failure == "manifest":
        release_doc["assets"] = [
            item for item in release_doc["assets"] if item["name"] != MANIFEST_ASSET_NAME
        ]
    else:
        if failure == "signature":
            release_doc["assets"] = [
                item for item in release_doc["assets"] if item["name"] != SIGNATURE_ASSET_NAME
            ]
        else:
            documents["https://example.test/update.sig"] = b"not-a-valid-signature"
    documents[tag_url] = json.dumps(release_doc).encode()

    with pytest.raises(ReleaseError):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", _Opener(documents), public_key=public, api_root="https://api.test"
        )


def test_fetch_release_by_tag_rejects_missing_and_duplicate_assets():
    private, public = _keypair()
    for mutation in ("missing-source", "duplicate-source"):
        documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
        release_doc = json.loads(documents[tag_url])
        if mutation == "missing-source":
            release_doc["assets"] = [
                item for item in release_doc["assets"] if item["name"] != "liovault-0.2.0-source.zip"
            ]
        else:
            release_doc["assets"].append(
                next(item for item in release_doc["assets"] if item["name"] == "liovault-0.2.0-source.zip")
            )
        documents[tag_url] = json.dumps(release_doc).encode()
        with pytest.raises(ReleaseError):
            _fetch_release_by_tag(
                "Luo-Lio/liovault",
                "v0.2.0",
                _Opener(documents),
                public_key=public,
                api_root="https://api.test",
            )


def test_fetch_release_by_tag_rejects_non_https_asset_url():
    private, public = _keypair()
    documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
    release_doc = json.loads(documents[tag_url])
    next(item for item in release_doc["assets"] if item["name"] == "liovault-0.2.0-source.zip")[
        "browser_download_url"
    ] = "http://example.test/source.zip"
    documents[tag_url] = json.dumps(release_doc).encode()

    with pytest.raises(ReleaseError, match="不是 HTTPS"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", _Opener(documents), public_key=public, api_root="https://api.test"
        )


@pytest.mark.parametrize(
    "size_change",
    [None, "1234", True, 1235],
    ids=["missing", "string", "boolean", "mismatch"],
)
def test_fetch_release_by_tag_requires_integer_matching_github_asset_size(size_change):
    private, public = _keypair()
    documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
    release_doc = json.loads(documents[tag_url])
    source_asset = next(
        item for item in release_doc["assets"] if item["name"] == "liovault-0.2.0-source.zip"
    )
    if size_change is None:
        source_asset.pop("size")
    else:
        source_asset["size"] = size_change
    documents[tag_url] = json.dumps(release_doc).encode()

    with pytest.raises(ReleaseError):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", _Opener(documents), public_key=public, api_root="https://api.test"
        )


@pytest.mark.parametrize(
    "key_id_change",
    [None, "", "ed25519:other"],
    ids=["missing", "empty", "mismatch"],
)
def test_fetch_release_by_tag_requires_builtin_manifest_key_id(key_id_change):
    private, public = _keypair()
    manifest = _tag_manifest()
    if key_id_change is None:
        manifest.pop("keyId")
    else:
        manifest["keyId"] = key_id_change
    documents, _ = _github_tag_documents(private, manifest=manifest)

    with pytest.raises(ReleaseError, match="keyId"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault",
            "v0.2.0",
            _Opener(documents),
            public_key=public,
            api_root="https://api.test",
        )


def test_fetch_release_by_tag_does_not_fall_back_to_latest_on_network_failure():
    opener = _Opener({})
    expected_url = "https://api.test/repos/Luo-Lio/liovault/releases/tags/v0.2.0"

    with pytest.raises(ReleaseError, match="无法连接 GitHub"):
        _fetch_release_by_tag(
            "Luo-Lio/liovault", "v0.2.0", opener, api_root="https://api.test"
        )

    assert opener.urls == [expected_url]


def test_fetch_release_by_tag_allows_explicit_unsigned_mode_without_latest_fallback():
    private, public = _keypair()
    documents, tag_url = _github_tag_documents(private, manifest=_tag_manifest())
    release_doc = json.loads(documents[tag_url])
    release_doc["assets"] = [
        item for item in release_doc["assets"] if item["name"] != SIGNATURE_ASSET_NAME
    ]
    documents[tag_url] = json.dumps(release_doc).encode()
    opener = _Opener(documents)

    candidate = _fetch_release_by_tag(
        "Luo-Lio/liovault",
        "v0.2.0",
        opener,
        public_key=public,
        api_root="https://api.test",
        require_signature=False,
    )

    assert candidate.tag == "v0.2.0"
    assert opener.urls == [tag_url, "https://example.test/update.json"]
