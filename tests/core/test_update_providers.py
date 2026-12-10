from types import SimpleNamespace

import pytest

from core.game_update_contract import UpdateMode
from core.registry import _validate_update_provider, load_update_providers


def _mode(mode_id: str = "light") -> UpdateMode:
    return UpdateMode(id=mode_id, label=mode_id, description="")


def _provider(**overrides):
    values = {
        "modes": (_mode(),),
        "uses_manifest": True,
        "manifest_rules_version": 1,
        "light_payload": {},
        "default_manifest_cdn": lambda: "",
        "check": lambda ctx: {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_game_without_update_entry_is_not_a_provider(tmp_path):
    games_root = tmp_path / "games"
    games_root.mkdir()
    (games_root / "index.json").write_text(
        '{"schema": 1, "games": [{"id": "plain", "entry": "games.plain.module:MODULE"}]}',
        encoding="utf-8",
    )

    assert load_update_providers(games_root) == {}


def test_missing_update_entry_directory_returns_empty(tmp_path):
    assert load_update_providers(tmp_path / "missing") == {}


def test_update_provider_rejects_missing_or_wrong_fields():
    _validate_update_provider(_provider())

    with pytest.raises(TypeError, match="modes"):
        _validate_update_provider(_provider(modes=()))
    with pytest.raises(TypeError, match="Mode"):
        _validate_update_provider(_provider(modes=({"id": "light"},)))
    with pytest.raises(TypeError, match="uses_manifest"):
        _validate_update_provider(_provider(uses_manifest=1))
    with pytest.raises(TypeError, match="manifest_rules_version"):
        _validate_update_provider(_provider(manifest_rules_version=True))
    with pytest.raises(TypeError, match="light_payload"):
        _validate_update_provider(_provider(light_payload=[]))
    with pytest.raises(TypeError, match="default_manifest_cdn"):
        _validate_update_provider(_provider(default_manifest_cdn=""))
    with pytest.raises(TypeError, match="check"):
        _validate_update_provider(_provider(check=None))
