from pathlib import Path

import pytest

from umbod.config import load_server_app_config
from umbod.config.operator import OperatorSettings


@pytest.mark.parametrize("value", ["", "invalid:/private/wheel", '{"generation":1,"packages":[]}'])
def test_operator_selection_survives_derivation_but_not_public_serialization(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root")
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", value)
    env_file = str(tmp_path / ".env")
    operator = OperatorSettings(_env_file=env_file)
    settings = load_server_app_config(env_file)

    assert settings.installed_connectors == operator.installed_connectors == value
    for model in (operator, settings):
        assert "installed_connectors" not in model.model_dump()
        assert "installed_connectors" not in repr(model)


def test_absent_selection_preserves_legacy_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root")
    monkeypatch.delenv("UMBOD_INSTALLED_CONNECTORS", raising=False)
    assert load_server_app_config(str(tmp_path / ".env")).installed_connectors is None
