# tests/test_skeleton.py
import urllib.error
import urllib.request

import pytest


def test_packages_importable():
    import games  # noqa: F401

def test_repo_root_fixture(repo_root):
    assert (repo_root / "docs" / "technical" / "architecture.md").is_file()
    assert (repo_root / "pyproject.toml").is_file()

def test_offline_opener_refuses_network(offline_opener):
    with pytest.raises(urllib.error.URLError):
        offline_opener.open(urllib.request.Request("http://127.0.0.1:1/x"))
