import json

from core.jsonutil import (
    compact_json_bytes,
    default_json_bytes,
    indented_json_bytes,
    json_bytes,
)


def test_json_bytes_preserves_compact_and_newline_modes():
    value = {"name": "青春", "items": [1, 2]}

    assert compact_json_bytes(value) == (
        (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
        .encode("utf-8")
    )
    assert compact_json_bytes(value, newline=False) == json.dumps(
        value, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def test_json_bytes_preserves_indented_and_default_modes():
    value = {"name": "青春", "items": [1, 2]}

    assert indented_json_bytes(value) == (
        (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    assert default_json_bytes(value) == (
        (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
    )
    assert json_bytes(value, ensure_ascii=True, indent=None) == json.dumps(
        value, ensure_ascii=True, indent=None
    ).encode("utf-8")
