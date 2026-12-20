from pytest import MonkeyPatch

from tests.umbod.config.operator_config import build_config_from_env as _config


def test_connector_store_settings_use_environment_variable_names(monkeypatch: MonkeyPatch) -> None:
    settings = _config(
        monkeypatch,
        UMBOD_CONNECTOR_STORE="sqlite",
        UMBOD_CONNECTOR_STORE_SQLITE_PATH="/tmp/umbod.sqlite3",
    )

    assert settings.connector_store.type == "sqlite"
    assert settings.connector_store.sqlite_path == "/tmp/umbod.sqlite3"
