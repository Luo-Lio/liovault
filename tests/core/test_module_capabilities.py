from types import SimpleNamespace

import pytest

from core.module import (
    has_optional_capability,
    optional_capability,
)
from core.registry import _validate_optional_capabilities


@pytest.mark.parametrize("accessor", [optional_capability, has_optional_capability])
def test_unknown_optional_capability_name_raises_value_error(accessor):
    with pytest.raises(ValueError, match="未知"):
        accessor(SimpleNamespace(), "fetch_bundel")


def test_optional_capability_presence_and_missing_behavior():
    module = SimpleNamespace(
        fetch_bundle=lambda: b"bundle",
        stream_bundles=False,
        MANIFEST_RULES_VERSION=3,
    )

    assert callable(optional_capability(module, "fetch_bundle"))
    assert has_optional_capability(module, "fetch_bundle")
    assert optional_capability(module, "stream_bundles") is False
    assert has_optional_capability(module, "stream_bundles")
    assert optional_capability(module, "MANIFEST_RULES_VERSION") == 3
    assert optional_capability(SimpleNamespace(asset_version="appv112"), "asset_version") == "appv112"
    assert optional_capability(module, "export_bundle") is None
    assert not has_optional_capability(module, "export_bundle")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("fetch_bundle", "not callable"),
        ("stream_bundles", 1),
        ("CDN", 42),
        ("MANIFEST_RULES_VERSION", True),
    ],
)
def test_registry_rejects_wrong_optional_capability_type(name, value):
    module = SimpleNamespace(**{name: value})

    with pytest.raises(TypeError, match=name):
        _validate_optional_capabilities(module, "test-entry")


def test_registry_allows_missing_optional_capabilities():
    _validate_optional_capabilities(SimpleNamespace(), "test-entry")
    _validate_optional_capabilities(SimpleNamespace(asset_version="appv112"), "test-entry")
