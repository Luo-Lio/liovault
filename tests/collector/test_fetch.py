# tests/collector/test_fetch.py
import hashlib
import os
import pathlib
import struct
import urllib.error

import pytest

import collector.fetch as fetch_module
from collector.fetch import check_bundle, fetch_bundle


def _fake_unityfs(payload=b"", declared=None):
    head = b"UnityFS\x00" + struct.pack(">i", 6) + b"5.x\x00" + b"0\x00"
    return head + struct.pack(">q", declared if declared is not None else len(head) + 8 + len(payload)) + payload


def test_extended_path_converts_windows_drive_and_unc(monkeypatch):
    monkeypatch.setattr(fetch_module.os, "name", "nt")
    assert fetch_module._extended_path(r"C:\cache\bundle") == r"\\?\C:\cache\bundle"
    assert fetch_module._extended_path("C:/cache/bundle") == r"\\?\C:\cache\bundle"
    assert fetch_module._extended_path(r"\\server\share\bundle") == r"\\?\UNC\server\share\bundle"
    assert fetch_module._extended_path("//server/share/bundle") == r"\\?\UNC\server\share\bundle"
    assert fetch_module._extended_path(r"\\?\C:\cache\bundle") == r"\\?\C:\cache\bundle"


def test_extended_path_is_unchanged_on_non_windows(monkeypatch):
    path = pathlib.Path("cache") / "bundle"
    monkeypatch.setattr(fetch_module.os, "name", "posix")
    assert fetch_module._extended_path(path) == os.fspath(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length paths are required")
def test_long_cache_path_writes_and_reads_meta(tmp_path):
    bundle = "/".join(["segment0123456789"] * 14 + ["asset.bundle"])
    cache_path = fetch_module.cache_file(tmp_path, bundle)
    assert len(str(cache_path)) > 260

    body = _fake_unityfs(b"long-path")

    class Serves:
        def open(self, req, timeout=None):
            return _Resp(body)

    assert fetch_bundle("https://example.invalid/", bundle, tmp_path, opener=Serves()) == body
    extended_cache_path = pathlib.Path(fetch_module._extended_path(cache_path))
    extended_meta_path = pathlib.Path(
        fetch_module._extended_path(cache_path.with_name(cache_path.name + ".meta"))
    )
    assert extended_cache_path.read_bytes() == body
    assert extended_meta_path.is_file()

def test_check_bundle_ok_truncation_magic():
    assert check_bundle(_fake_unityfs(b"abc")) == (True, "ok")
    ok, why = check_bundle(_fake_unityfs(b"abc", declared=999))
    assert not ok and "声明长度" in why
    assert check_bundle(b"NOTUNITY" + b"\x00" * 32)[0] is False

def test_cache_hit_is_also_validated(tmp_path):
    # 损坏的缓存必须被隔离并重新取包(此处 opener 离线 -> 报网络错)
    cached = fetch_module.cache_file(tmp_path, "deadbeef.bundle")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"corrupt")
    class Boom:
        def open(self, req, timeout=None): raise urllib.error.URLError("offline")
    with pytest.raises(RuntimeError):
        fetch_bundle("https://example.invalid/", "deadbeef.bundle", tmp_path, opener=Boom())
    assert not cached.exists()
    assert cached.with_name(cached.name + ".bad").exists()

def test_good_cache_hit_is_used_without_network(tmp_path):
    cached = fetch_module.cache_file(tmp_path, "deadbeef.bundle")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(_fake_unityfs(b"x"))
    class Boom:
        def open(self, req, timeout=None): raise AssertionError("不应联网")
    assert fetch_bundle("https://example.invalid/", "deadbeef.bundle", tmp_path, opener=Boom()).startswith(b"UnityFS\x00")

class _Resp:
    def __init__(self, body): self._body = body
    def read(self): return self._body
    def __enter__(self): return self
    def __exit__(self, *a): return False

def test_transient_failure_is_retried_then_succeeds(tmp_path):
    # 单项下载失败 -> 重试,上限 3 次;遵守 429/5xx 退避
    calls = []
    class Flaky:
        def open(self, req, timeout=None):
            calls.append(req.full_url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, None)
            return _Resp(_fake_unityfs(b"ok"))
    got = fetch_bundle("https://example.invalid/", "ffffffff.bundle", tmp_path,
                       opener=Flaky(), sleep=lambda s: None)      # 注入 sleep,不真等待
    assert got.startswith(b"UnityFS\x00") and len(calls) == 3

def test_retry_exhaustion_raises_after_three_attempts(tmp_path):
    calls = []
    class Always:
        def open(self, req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, None)
    with pytest.raises(RuntimeError):
        fetch_bundle("https://example.invalid/", "eeeeeeee.bundle", tmp_path,
                     opener=Always(), sleep=lambda s: None)
    assert len(calls) == 3                                          # 恰好 3 次,不多不少

def test_rate_limit_429_is_retried(tmp_path):
    # 遵守 429 / 5xx 的退避重试 —— 429 必须可重试
    calls = []
    class RateLimited:
        def open(self, req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 429, "slow down", {}, None)
    with pytest.raises(RuntimeError):
        fetch_bundle("https://example.invalid/", "cccccccc.bundle", tmp_path,
                     opener=RateLimited(), sleep=lambda s: None)
    assert len(calls) == 3

def test_socket_timeout_is_retried_then_succeeds(tmp_path):
    # socket 读超时未必包成 URLError；单包超时不能让整批补采直接退出。
    calls = []
    class SlowOnce:
        def open(self, req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise TimeoutError("read timed out")
            return _Resp(_fake_unityfs(b"ok"))
    got = fetch_bundle("https://example.invalid/", "99999999.bundle", tmp_path,
                       opener=SlowOnce(), sleep=lambda s: None)
    assert got.startswith(b"UnityFS\x00") and len(calls) == 2

def test_client_error_is_not_retried(tmp_path):
    # 404 是永久失败,重试没有意义 -> 只尝试 1 次
    calls = []
    class NotFound:
        def open(self, req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 404, "nope", {}, None)
    with pytest.raises(RuntimeError):
        fetch_bundle("https://example.invalid/", "dddddddd.bundle", tmp_path,
                     opener=NotFound(), sleep=lambda s: None)
    assert len(calls) == 1

def test_expected_sha256_mismatch_on_cache_hit_isolates_and_refetches(tmp_path):
    # 落实审查意见 A:已知预期哈希时,内容不符的缓存不得被当成对包
    good = _fake_unityfs(b"right")
    cached = fetch_module.cache_file(tmp_path, "deadbeef.bundle")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(_fake_unityfs(b"wrong"))
    class Serves:
        def open(self, req, timeout=None): return _Resp(good)
    got = fetch_bundle("https://example.invalid/", "deadbeef.bundle", tmp_path,
                       opener=Serves(), expected_sha256=hashlib.sha256(good).hexdigest())
    assert got == good
    assert cached.with_name(cached.name + ".bad").exists()     # 错包被隔离,未留在缓存里

def test_expected_sha256_mismatch_after_download_raises(tmp_path):
    class Serves:
        def open(self, req, timeout=None): return _Resp(_fake_unityfs(b"wrong"))
    with pytest.raises(RuntimeError):
        fetch_bundle("https://example.invalid/", "aaaaaaaa.bundle", tmp_path,
                     opener=Serves(), expected_sha256="0" * 64)
    assert not fetch_module.cache_file(tmp_path, "aaaaaaaa.bundle").exists()  # 错包不得留在缓存里

def test_accept_republished_takes_stable_mismatched_content(tmp_path):
    # 官方同名重发:连续两次字节一致且结构完整时接受,而不是一直失败
    body = _fake_unityfs(b"republished")
    calls = []
    class Serves:
        def open(self, req, timeout=None):
            calls.append(1)
            return _Resp(body)
    got = fetch_bundle(
        "https://example.invalid/", "bbbbbbbb.bundle", tmp_path,
        opener=Serves(), expected_sha256="0" * 64,
        accept_republished=True, sleep=lambda s: None,
    )
    assert got == body
    assert len(calls) == 2

def test_accept_republished_rejects_unstable_content(tmp_path):
    # 两次内容不同说明不是稳定的官方重发,仍要失败
    payloads = [_fake_unityfs(b"one"), _fake_unityfs(b"two")]
    calls = []
    class Flips:
        def open(self, req, timeout=None):
            data = payloads[len(calls)]
            calls.append(1)
            return _Resp(data)
    with pytest.raises(RuntimeError, match="不稳定"):
        fetch_bundle(
            "https://example.invalid/", "cccccccc.bundle", tmp_path,
            opener=Flips(), expected_sha256="0" * 64,
            accept_republished=True, sleep=lambda s: None,
        )

def test_accept_republished_confirms_after_retry_budget_spent(tmp_path):
    # 前两次是网络错误,第三次才拿到不符内容:双次核对仍要补一次请求,
    # 不能因为重试预算用尽就直接失败。
    body = _fake_unityfs(b"republished")
    calls = []
    class FlakyThenServes:
        def open(self, req, timeout=None):
            calls.append(1)
            if len(calls) <= 2:
                raise urllib.error.URLError("temporary")
            return _Resp(body)
    got = fetch_bundle(
        "https://example.invalid/", "dddddddd.bundle", tmp_path,
        opener=FlakyThenServes(), expected_sha256="0" * 64,
        accept_republished=True, sleep=lambda s: None,
    )
    assert got == body
    assert len(calls) == 4


def test_expected_sha256_match_uses_cache_without_network(tmp_path):
    good = _fake_unityfs(b"right")
    cached = fetch_module.cache_file(tmp_path, "deadbeef.bundle")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(good)
    class Boom:
        def open(self, req, timeout=None): raise AssertionError("不应联网")
    assert fetch_bundle("https://example.invalid/", "deadbeef.bundle", tmp_path,
                        opener=Boom(), expected_sha256=hashlib.sha256(good).hexdigest()) == good


# --- 官方同名重发的版本戳验鲜(2026-10-26) -------------------------------------
# 官方不给逐包哈希,且会把同名 bundle 重新发布(实测剧情章节数会增加)。
# 缓存按清单版本盖戳:版本一致零网络;不一致 HEAD 验一次,内容变了就重下。


class _HeadAwareOpener:
    """按 URL 返回 HEAD 元数据或 GET 字节的假源(官方替身)。"""

    def __init__(self, etag="v1", body=None):
        self.body = body if body is not None else _fake_unityfs(b"v1")
        self.etag = etag
        self.heads = 0
        self.gets = 0

    def with_body(self, etag, body):
        """官方同名重发:换内容与 ETag。"""
        self.etag = etag
        self.body = body
        return self

    def open(self, request, timeout=None):
        if getattr(request, "method", "GET") == "HEAD":
            self.heads += 1
            return _FakeResponse(b"", {"ETag": self.etag, "Content-Length": str(len(self.body))})
        self.gets += 1
        return _FakeResponse(self.body, {"ETag": self.etag, "Content-Length": str(len(self.body))})


class _FakeResponse:
    """带 headers 的最小响应。"""

    def __init__(self, body, headers):
        self._body = body
        self.headers = headers

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_same_version_stamp_hits_cache_without_network(tmp_path):
    """版本戳一致 → 零 HEAD 零 GET(缓存命中快路径不变)。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener()
    first = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    assert opener.gets == 1 and opener.heads == 0
    again = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    assert again == first
    assert opener.gets == 1 and opener.heads == 0


def test_new_catalog_version_detects_republished_bundle(tmp_path):
    """清单版本更新 + 官方同名重发(ETag 变)→ HEAD 一次,重下新内容并盖新戳。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener(etag="etag-old")
    fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    # 官方更新:清单版本变了,bundle 同名重发。
    new_body = _fake_unityfs(b"v2-content")
    opener.with_body("etag-new", new_body)
    second = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v2")
    assert second == new_body
    assert opener.gets == 2 and opener.heads == 1
    # 新戳生效:同版本再来一次,零网络。
    third = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v2")
    assert third == new_body
    assert opener.gets == 2 and opener.heads == 1


def test_new_catalog_version_same_content_restamps_without_download(tmp_path):
    """清单版本更新但 bundle 没变 → HEAD 一次,内容一致,盖新戳不重下。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener(etag="same-etag")
    first = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    second = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v2")
    assert second == first
    assert opener.gets == 1 and opener.heads == 1
    # 已盖新戳:cat-v2 再来零网络。
    fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v2")
    assert opener.gets == 1 and opener.heads == 1


def test_new_catalog_version_head_failure_falls_back_to_cache(tmp_path):
    """HEAD 失败(离线)→ 回退缓存,不阻断采集。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener(etag="v1")
    first = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")

    class _DeadHead:
        def open(self, request, timeout=None):
            if getattr(request, "method", "GET") == "HEAD":
                raise urllib.error.URLError("offline")
            return opener.open(request, timeout=timeout)

    again = fetch_bundle(
        "https://cdn.invalid/", "a.bundle", cache, opener=_DeadHead(), catalog_version="cat-v2",
    )
    assert again == first


def test_old_cache_without_meta_compares_length(tmp_path):
    """版本戳之前的旧缓存(无 .meta)→ 长度比对,官方重发更大包时重下。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener(etag="v1")
    first = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    # 模拟旧缓存:抹掉 meta,官方重发更大内容(同 ETag 字段缺失的情形)。
    cached = fetch_module.cache_file(cache, "a.bundle")
    cached.with_name(cached.name + ".meta").unlink()
    opener.etag = ""  # HEAD 不回 ETag → 退化长度比对
    new_body = _fake_unityfs(b"much-longer-content-here")
    opener.body = new_body
    got = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v2")
    assert got == new_body and got != first


def test_no_catalog_version_is_pure_cache_mode(tmp_path):
    """不传清单版本(空串)→ 纯缓存模式,永不联网验鲜(兼容旧调用)。"""
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener()
    fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener)
    fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, expected_sha256=None)
    assert opener.gets == 1 and opener.heads == 0


def test_republish_download_accepts_new_content_despite_stale_expected_sha(tmp_path):
    """验鲜确认官方重发后:新内容与清单旧实测 sha 不符也接受(结构校验仍做)。"""
    import hashlib
    cache = tmp_path / "b"
    cache.mkdir()
    opener = _HeadAwareOpener(etag="etag-old")
    first = fetch_bundle("https://cdn.invalid/", "a.bundle", cache, opener=opener, catalog_version="cat-v1")
    stale_sha = hashlib.sha256(first).hexdigest()
    # 官方重发 + 清单还带着旧实测 sha。
    new_body = _fake_unityfs(b"official-new-content")
    opener.with_body("etag-new", new_body)
    got = fetch_bundle(
        "https://cdn.invalid/", "a.bundle", cache, opener=opener,
        expected_sha256=stale_sha, catalog_version="cat-v2",
    )
    assert got == new_body


def test_403_falls_back_to_tls13_opener(tmp_path, monkeypatch):
    """官方 CDN 用 TLS 1.2 握手回 403 时,换 TLS 1.3 再取一次。"""
    import collector.fetch as fetch_module

    calls = []

    class Legacy:
        def open(self, req, timeout=None):
            calls.append("tls12")
            raise urllib.error.HTTPError(req.full_url, 403, "blocked", {}, None)

    class Modern:
        def open(self, req, timeout=None):
            calls.append("tls13")
            return _Resp(_fake_unityfs(b"ok"))

    monkeypatch.setattr(fetch_module, "no_proxy_opener", lambda: Legacy())
    monkeypatch.setattr(fetch_module, "tls13_opener", lambda: Modern())

    got = fetch_bundle(
        "https://example.invalid/", "abcd.bundle", tmp_path, sleep=lambda s: None, attempts=2
    )
    assert got.startswith(b"UnityFS\x00")
    assert calls == ["tls12", "tls13"]


def test_read_disconnect_is_retried(tmp_path):
    """响应体读到一半断连(RemoteDisconnected)必须按网络失败重试,不能整批退出。"""
    import http.client

    calls = []

    class HalfClosedResp(_Resp):
        def read(self):
            raise http.client.RemoteDisconnected("Remote end closed connection without response")

    class FlakyBody:
        def open(self, req, timeout=None):
            calls.append(req.full_url)
            if len(calls) == 1:
                return HalfClosedResp(b"")
            return _Resp(_fake_unityfs(b"ok"))

    got = fetch_bundle(
        "https://example.invalid/", "abcd.bundle", tmp_path, opener=FlakyBody(),
        sleep=lambda s: None, attempts=2,
    )
    assert got.startswith(b"UnityFS\x00")
    assert len(calls) == 2


def test_incomplete_read_is_retried(tmp_path):
    """读取中断(IncompleteRead)同样按网络失败重试。"""
    import http.client

    calls = []

    class Truncated(_Resp):
        def read(self):
            raise http.client.IncompleteRead(b"UnityFS", 128)

    class FlakyBody:
        def open(self, req, timeout=None):
            calls.append(req.full_url)
            if len(calls) == 1:
                return Truncated(b"")
            return _Resp(_fake_unityfs(b"ok"))

    got = fetch_bundle(
        "https://example.invalid/", "abcd.bundle", tmp_path, opener=FlakyBody(),
        sleep=lambda s: None, attempts=2,
    )
    assert got.startswith(b"UnityFS\x00")
    assert len(calls) == 2


def test_retry_locked_retries_permission_error():
    """被占用一次后释放:重试拿到结果,不把整条任务拖垮。"""
    calls = []

    def operation():
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked")
        return b"ok"

    assert fetch_module._retry_locked(operation, sleep=lambda seconds: None) == b"ok"
    assert len(calls) == 3


def test_retry_locked_reraises_after_budget():
    """一直占用:重试预算用完后仍按原错误抛出,不吞错。"""

    def operation():
        raise PermissionError("locked")

    with pytest.raises(PermissionError):
        fetch_module._retry_locked(operation, sleep=lambda seconds: None)


def test_fetch_bundle_retries_locked_cache_file(tmp_path, monkeypatch):
    """缓存文件被短暂占用时,读取重试后仍走命中路径,不重新下载。"""
    body = _fake_unityfs(b"cached")
    cached = fetch_module.cache_file(tmp_path, "abcd.bundle")
    cached.parent.mkdir(parents=True)
    path = pathlib.Path(fetch_module._extended_path(cached))
    path.write_bytes(body)
    real_read = pathlib.Path.read_bytes
    attempts = []

    def flaky_read(self):
        attempts.append(self)
        if len(attempts) == 1:
            raise PermissionError("locked")
        return real_read(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", flaky_read)

    class NoNetwork:
        def open(self, req, timeout=None):
            raise AssertionError("命中缓存后不应联网")

    got = fetch_bundle(
        "https://example.invalid/", "abcd.bundle", tmp_path,
        opener=NoNetwork(), sleep=lambda seconds: None,
    )
    assert got == body
    assert len(attempts) == 2


def test_cache_files_are_sharded_by_name_digest(tmp_path):
    """缓存按包名摘要分片落盘,单个目录不会堆上万条长名文件。"""
    body = _fake_unityfs(b"ok")

    class Serves:
        def open(self, req, timeout=None):
            return _Resp(body)

    fetch_bundle("https://example.invalid/", "abcd.bundle", tmp_path, opener=Serves())
    cached = fetch_module.cache_file(tmp_path, "abcd.bundle")
    assert cached.is_file()
    assert cached.parent != tmp_path
    assert not (tmp_path / "abcd.bundle").exists()


def test_legacy_flat_cache_is_migrated(tmp_path):
    """旧版平铺缓存读取时就地搬进分片目录,不重新下载。"""
    body = _fake_unityfs(b"legacy")
    legacy = tmp_path / "abcd.bundle"
    legacy.write_bytes(body)
    legacy.with_name("abcd.bundle.meta").write_text(
        '{"etag": "", "version": ""}', encoding="utf-8"
    )

    class NoNetwork:
        def open(self, req, timeout=None):
            raise AssertionError("旧缓存迁移后不应联网")

    got = fetch_bundle("https://example.invalid/", "abcd.bundle", tmp_path, opener=NoNetwork())
    assert got == body
    cached = fetch_module.cache_file(tmp_path, "abcd.bundle")
    assert cached.is_file()
    assert not legacy.exists()


def test_retry_locked_does_not_retry_cannot_make():
    """目录项耗尽(ERROR_CANNOT_MAKE)不是短暂占用,只尝试一次。"""
    calls = []

    def operation():
        calls.append(1)
        raise OSError(0, "cannot make", None, 82)

    with pytest.raises(PermissionError):
        fetch_module._retry_locked(operation, sleep=lambda seconds: None)
    assert len(calls) == 1


def test_fetch_bundle_explains_full_cache_directory(tmp_path, monkeypatch):
    """写入遇到 ERROR_CANNOT_MAKE:不重试,错误里带可读提示。"""
    calls = []

    def refuse(self, data):
        calls.append(self)
        raise OSError(0, "cannot make", None, 82)

    monkeypatch.setattr(pathlib.Path, "write_bytes", refuse)

    class Serves:
        def open(self, req, timeout=None):
            return _Resp(_fake_unityfs(b"ok"))

    with pytest.raises(PermissionError, match="缓存目录已满"):
        fetch_bundle("https://example.invalid/", "aaaa1111.bundle", tmp_path, opener=Serves())
    assert len(calls) == 1


def test_quarantine_failure_still_redownloads(tmp_path, monkeypatch):
    """坏缓存改名失败(如目录项耗尽)时仍继续重下并覆盖,不让任务永远失败。"""
    cached = fetch_module.cache_file(tmp_path, "abcd.bundle")
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"corrupt")

    def refuse(*args, **kwargs):
        raise OSError(0, "cannot make", None, 82)

    monkeypatch.setattr(fetch_module.os, "replace", refuse)

    body = _fake_unityfs(b"fresh")

    class Serves:
        def open(self, req, timeout=None):
            return _Resp(body)

    got = fetch_bundle("https://example.invalid/", "abcd.bundle", tmp_path, opener=Serves())
    assert got == body
    assert cached.read_bytes() == body
