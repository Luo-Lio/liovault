import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core import fsutil
from core.fsutil import atomic_write_bytes, atomic_write_json, atomic_write_text


def _temporary_files(directory):
    return list(directory.glob(".*.tmp"))


def test_atomic_text_and_json_content_and_cleanup(tmp_path):
    text_path = tmp_path / "notes.txt"
    atomic_write_text(text_path, "line one\n雪")
    assert text_path.read_bytes() == "line one\n雪".encode()

    json_path = tmp_path / "document.json"
    document = {"title": "雪", "items": [1, 2]}
    atomic_write_json(json_path, document)
    expected = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    assert json_path.read_bytes() == expected
    assert not _temporary_files(tmp_path)


def test_atomic_bytes_writes_exact_payload_and_cleans_temp(tmp_path):
    target = tmp_path / "blob.bin"
    payload = b"\x00\xffpayload"

    atomic_write_bytes(target, payload)

    assert target.read_bytes() == payload
    assert not _temporary_files(tmp_path)


def test_missing_parent_raises_without_creating_directory_or_temp_file(tmp_path):
    missing_parent = tmp_path / "missing"

    with pytest.raises(FileNotFoundError):
        atomic_write_json(missing_parent / "document.json", {"ok": True})

    assert not missing_parent.exists()
    assert not _temporary_files(tmp_path)


def test_replace_failure_cleans_temporary_file_and_reraises(tmp_path, monkeypatch):
    target = tmp_path / "document.json"
    failure = OSError("replace failed")

    def fail_replace(source, destination):
        raise failure

    monkeypatch.setattr(fsutil.os, "replace", fail_replace)
    with pytest.raises(OSError) as raised:
        atomic_write_json(target, {"ok": True})

    assert raised.value is failure
    assert not target.exists()
    assert not _temporary_files(tmp_path)


def test_concurrent_writes_keep_complete_json_and_unique_temps(tmp_path):
    target = tmp_path / "shared.json"
    barrier = threading.Barrier(2)
    documents = [
        {"writer": index, "payload": str(index) * 100_000}
        for index in (1, 2)
    ]

    def write(document):
        barrier.wait()
        atomic_write_json(target, document)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(write, document) for document in documents]
        for future in futures:
            future.result()

    written = json.loads(target.read_text(encoding="utf-8"))
    assert written in documents
    assert not _temporary_files(tmp_path)
