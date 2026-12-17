import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from umbod.config import load_server_app_config


@pytest.fixture(autouse=True)
def isolated_telemetry_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in tuple(os.environ):
        if name.upper().startswith("UMBOD_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "telemetry-test-root")


def test_cluster_uses_shared_postgresql_for_projection_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in {
        "DEPLOYMENT_MODE": "cluster",
        "CONNECTOR_STORE": "postgresql",
        "CONNECTOR_STORE_POSTGRESQL_DSN": "dbname=umbod",
        "FILESYSTEM_CONTENT_BACKEND": "s3",
        "FILESYSTEM_S3_BUCKET": "shared-files",
        "TELEMETRY_ANALYTICS_ENABLED": "true",
        "TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED": "true",
        "TELEMETRY_ANALYTICS_RAW_ARCHIVE_ALL_SIGNALS": "true",
    }.items():
        monkeypatch.setenv(f"UMBOD_{key}", value)

    settings = load_server_app_config(".env")
    assert settings.connector_store.type == "postgresql"
    assert settings.connector_store.dsn.get_secret_value() == "dbname=umbod"
    assert settings.telemetry_analytics.raw_archive_all_signals

    monkeypatch.delenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN")
    with pytest.raises(ValueError, match="POSTGRESQL_DSN"):
        load_server_app_config(".env")


def test_receiver_configuration_has_no_deployment_selector() -> None:
    settings = load_server_app_config(".env")
    assert set(type(settings.otlp_receiver).model_fields) == {
        "host", "port", "enabled", "allow_unauthenticated", "max_request_bytes",
    }


def test_server_loads_receiver_from_dotenv(tmp_path: Path) -> None:
    env_file = tmp_path / "telemetry.env"
    env_file.write_text(
        "UMBOD_OTLP_ENABLED=true\nUMBOD_OTLP_ALLOW_UNAUTHENTICATED=true\n"
        "UMBOD_OTLP_HOST=127.0.0.1\nUMBOD_OTLP_PORT=9438\n"
        "UMBOD_OTLP_MAX_REQUEST_BYTES=2048\n",
        encoding="utf-8",
    )

    receiver = load_server_app_config(str(env_file)).otlp_receiver

    assert receiver.enabled
    assert receiver.host == "127.0.0.1"
    assert receiver.port == 9438
    assert receiver.max_request_bytes == 2048
    assert receiver.allow_unauthenticated


@pytest.mark.parametrize("port", ["0", "65536", "invalid"])
def test_server_rejects_invalid_receiver_port(monkeypatch: pytest.MonkeyPatch, port: str) -> None:
    monkeypatch.setenv("UMBOD_OTLP_PORT", port)

    with pytest.raises(ValidationError, match="otlp_port"):
        load_server_app_config(".env")
