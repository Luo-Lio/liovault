"""缓存原子替换回归:后台收尾线程与新任务并发时,缓存文件不能被写成半截。"""

import os
import pathlib
import struct

import collector.fetch as fetch_module
from collector.fetch import fetch_bundle


def _fake_unityfs(payload=b""):
    head = b"UnityFS\x00" + struct.pack(">i", 6) + b"5.x\x00" + b"0\x00"
    return head + struct.pack(">q", len(head) + 8 + len(payload)) + payload


class _Resp:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_bundle_writes_cache_via_atomic_replace(tmp_path, monkeypatch):
    """新包先写临时文件再整文件替换，缓存路径从不被直接截断写入。"""
    body = _fake_unityfs(b"atomic")
    name = "deadbeef.bundle"
    target = fetch_module.cache_file(tmp_path, name)
    calls = []
    real_replace = os.replace

    def spy(src, dst):
        src_path = pathlib.Path(src)
        dst_path = pathlib.Path(dst)
        if dst_path.name == name:
            # 替换前目标尚不存在，新内容已经完整落在同目录临时文件里。
            assert not pathlib.Path(fetch_module._extended_path(target)).exists()
            assert src_path.read_bytes() == body
            assert src_path.parent == pathlib.Path(fetch_module._extended_path(target.parent))
            calls.append((src_path, dst_path))
        return real_replace(src, dst)

    monkeypatch.setattr(fetch_module.os, "replace", spy)

    class Serves:
        def open(self, req, timeout=None):
            return _Resp(body)

    assert fetch_bundle("https://example.invalid/", name, tmp_path, opener=Serves()) == body
    assert len(calls) == 1
    assert pathlib.Path(fetch_module._extended_path(target)).read_bytes() == body
    assert not list(target.parent.glob(f".{name}.*.tmp"))


def test_fetch_bundle_keeps_old_cache_intact_until_replace(tmp_path, monkeypatch):
    """换版本重下同名包时，替换前旧缓存仍是完整旧内容，不会被截断。"""
    old_body = _fake_unityfs(b"old-content")
    new_body = _fake_unityfs(b"new")
    name = "cafebabe.bundle"
    target = fetch_module.cache_file(tmp_path, name)
    pathlib.Path(fetch_module._extended_path(target.parent)).mkdir(parents=True)
    pathlib.Path(fetch_module._extended_path(target)).write_bytes(old_body)
    seen_before_replace = []
    real_replace = os.replace

    def spy(src, dst):
        dst_path = pathlib.Path(dst)
        if dst_path.name == name:
            current = pathlib.Path(fetch_module._extended_path(target)).read_bytes()
            seen_before_replace.append((current, pathlib.Path(src).read_bytes()))
        return real_replace(src, dst)

    monkeypatch.setattr(fetch_module.os, "replace", spy)

    class Fresh:
        def open(self, req, timeout=None):
            if getattr(req, "get_method", lambda: "GET")() == "HEAD":
                resp = _Resp(b"")
                resp.headers = {"ETag": '"v2"', "Content-Length": str(len(new_body))}
                return resp
            return _Resp(new_body)

    got = fetch_bundle(
        "https://example.invalid/", name, tmp_path,
        opener=Fresh(), catalog_version="v2",
    )
    assert got == new_body
    assert seen_before_replace == [(old_body, new_body)]
    assert pathlib.Path(fetch_module._extended_path(target)).read_bytes() == new_body
