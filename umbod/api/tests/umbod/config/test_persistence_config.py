from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from umbod.config import (
    AppConfig,
    ConnectorStoreConfig,
    InMemoryConnectorStoreConfig,
    OperatorSettings,
    PostgreSQLConnectorStoreConfig,
    SQLiteConnectorStoreConfig,
    build_app_config,
    inspect_app_config,
    load_server_app_config,
    redact_app_config,
    safe_app_config_dump,
)


@pytest.mark.parametrize("mode", ["standalone", "cluster"])
def test_operator_rejects_inmemory_storage(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_DEPLOYMENT_MODE", mode)
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "inmemory")
    with pytest.raises(ValidationError, match="UMBOD_CONNECTOR_STORE"):
        OperatorSettings(_env_file=None)


@pytest.mark.parametrize("path", [":memory:", "file::memory:", "file:db?mode=memory"])
def test_server_rejects_temporary_sqlite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "sqlite")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_SQLITE_PATH", path)
    with pytest.raises(ValueError, match="persistent storage"):
        load_server_app_config(str(tmp_path / ".env"))


def test_cluster_rejects_sqlite_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_DEPLOYMENT_MODE", "cluster")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "sqlite")
    with pytest.raises(ValueError, match="requires UMBOD_CONNECTOR_STORE=postgresql"):
        build_app_config(OperatorSettings(_env_file=None))


def test_cluster_cannot_fall_back_to_default_storage() -> None:
    with pytest.raises(ValidationError, match="requires UMBOD_CONNECTOR_STORE=postgresql"):
        AppConfig(runtime={"deployment_mode": "cluster"})


def test_unknown_deployment_mode_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_DEPLOYMENT_MODE", "clustr")
    with pytest.raises(ValidationError, match="deployment_mode"):
        OperatorSettings(_env_file=None)


@pytest.mark.parametrize("mode", ["standalone", "cluster"])
def test_deployment_mode_keeps_the_same_external_store(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_DEPLOYMENT_MODE", mode)
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "postgresql")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "dbname=umbod")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA", "existing")
    monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_BACKEND", "s3")
    monkeypatch.setenv("UMBOD_FILESYSTEM_S3_BUCKET", "shared-files")
    config = build_app_config(OperatorSettings(_env_file=None))
    entries = {item.variable: item.value for group in inspect_app_config(config).groups for item in group.entries}
    assert entries["UMBOD_DEPLOYMENT_MODE"] == mode
    assert entries["UMBOD_PROFILE"] == "local"
    assert entries["UMBOD_AUTH"] == "simulation"
    assert config.admin_authentication.mode == "simulation"
    assert config.mcp.auth_mode == "single_test_user"
    assert config.runtime.deployment_mode == mode
    assert config.filesystem.content.type == "s3"
    assert config.filesystem.content.bucket == "shared-files"
    assert config.connector_store == PostgreSQLConnectorStoreConfig(dsn=SecretStr("dbname=umbod"), schema="existing")


def test_default_connector_store_preserves_serialized_shape() -> None:
    config = AppConfig()

    assert config.runtime.deployment_mode == "standalone"
    assert isinstance(config.connector_store, InMemoryConnectorStoreConfig)
    assert config.connector_store.model_dump() == {
        "type": "inmemory",
        "sqlite_path": ".data/umbod.sqlite3",
    }


def test_sqlite_connector_store_is_discriminated() -> None:
    config = AppConfig(connector_store={"type": "sqlite", "sqlite_path": "store.sqlite3"})

    assert isinstance(config.connector_store, SQLiteConnectorStoreConfig)
    assert config.connector_store.type == "sqlite"
    assert config.connector_store.sqlite_path == "store.sqlite3"


def test_legacy_connector_store_instance_remains_accepted() -> None:
    legacy = ConnectorStoreConfig(type="sqlite", sqlite_path="legacy.sqlite3")

    config = AppConfig(connector_store=legacy)

    assert isinstance(config.connector_store, SQLiteConnectorStoreConfig)
    assert config.connector_store.model_dump() == legacy.model_dump()


def test_unsupported_connector_store_backend_fails_validation() -> None:
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        AppConfig(connector_store={"type": "unsupported"})


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://umbod:credential-sentinel@db/umbod",
        "postgres://umbod:credential-sentinel@db1:5432,db2:5433/umbod?sslmode=require",
        "host=db dbname=umbod password='credential-sentinel with spaces'",
    ],
)
def test_postgresql_operator_configuration_uses_a_secret_and_default_schema(
    monkeypatch: pytest.MonkeyPatch, dsn: str,
) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "postgresql")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", dsn)
    operator = OperatorSettings(_env_file=None)
    config = build_app_config(operator)

    assert isinstance(config.connector_store, PostgreSQLConnectorStoreConfig)
    assert config.connector_store.dsn == SecretStr(dsn)
    assert config.connector_store.schema == "public"
    assert config.connector_store.is_durable
    assert "credential-sentinel" not in repr(operator)
    assert "credential-sentinel" not in operator.model_dump_json()


def test_postgresql_fields_keep_operator_source_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN=dbname=dotenv\n")
    monkeypatch.delenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", raising=False)
    assert OperatorSettings(_env_file=dotenv).connector_store_postgresql_dsn == SecretStr("dbname=dotenv")

    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "dbname=environment")
    assert OperatorSettings(_env_file=dotenv).connector_store_postgresql_dsn == SecretStr("dbname=environment")
    assert OperatorSettings(
        _env_file=dotenv, connector_store_postgresql_dsn=SecretStr("dbname=explicit"),
    ).connector_store_postgresql_dsn == SecretStr("dbname=explicit")


def test_sqlite_ignores_unused_postgresql_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "sqlite")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "invalid conninfo")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA", "invalid%")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.connector_store.type == "sqlite"


def test_postgresql_schema_override_keeps_analytics_independent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "postgresql")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "dbname=umbod")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA", 'Umbod "application"')
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_SQLITE_PATH", "analytics.sqlite3")
    monkeypatch.setenv("UMBOD_TELEMETRY_ANALYTICS_SQLITE_PATH", "analytics.sqlite3")
    monkeypatch.setenv("UMBOD_TELEMETRY_ANALYTICS_ENABLED", "true")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert isinstance(config.connector_store, PostgreSQLConnectorStoreConfig)
    assert config.connector_store.schema == 'Umbod "application"'
    assert config.telemetry_analytics.enabled


def test_postgresql_dsn_is_redacted_from_configuration_output() -> None:
    config = AppConfig(connector_store={
        "type": "postgresql", "dsn": "postgresql://umbod:credential-sentinel@db/umbod",
    })

    for output in (repr(config), repr(config.model_dump()), config.model_dump_json(),
                   repr(redact_app_config(config)), inspect_app_config(config).model_dump_json()):
        assert "credential-sentinel" not in output
    assert safe_app_config_dump(config)["connector_store"] == {
        "type": "postgresql", "schema": "public",
    }


@pytest.mark.parametrize(
    "settings,error",
    [
        ({}, "dsn"),
        ({"dsn": "   "}, "must not be blank"),
        ({"dsn": "postgresql://umbod:credential-sentinel@db:bad/umbod"}, "URI or conninfo"),
        ({"dsn": "postgresql://umbod:credential-sentinel%1@db/umbod"}, "URI or conninfo"),
        ({"dsn": "credential-sentinel"}, "URI or conninfo"),
        ({"dsn": "host=db password='credential-sentinel"}, "URI or conninfo"),
        ({"dsn": {"unexpected": "credential-sentinel"}}, "valid string"),
    ],
)
def test_invalid_postgresql_dsn_fails_closed_without_exposing_credentials(
    settings: dict[str, object], error: str,
) -> None:
    with pytest.raises(ValidationError, match=error) as failure:
        AppConfig(connector_store={"type": "postgresql", **settings})

    assert "credential-sentinel" not in failure.value.json()
    assert "credential-sentinel" not in str(failure.value)
    assert "credential-sentinel" not in repr(failure.value.errors())


@pytest.mark.parametrize("schema", ["", " ", "invalid%", "invalid\x00", "é" * 32])
def test_invalid_postgresql_schema_does_not_expose_raw_dsn(schema: str) -> None:
    with pytest.raises(ValidationError, match="UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA") as failure:
        PostgreSQLConnectorStoreConfig.model_validate({
            "dsn": "postgresql://umbod:credential-sentinel@db/umbod", "schema": schema,
        })

    assert "credential-sentinel" not in failure.value.json()


def test_app_policy_validation_does_not_expose_nested_raw_dsn() -> None:
    with pytest.raises(ValidationError, match="identity namespace") as failure:
        AppConfig.model_validate({
            "connector_store": {
                "type": "postgresql", "dsn": "postgresql://umbod:credential-sentinel@db/umbod",
            },
            "personal_connections": {"enabled": True},
        })

    assert "credential-sentinel" not in str(failure.value)
    assert "credential-sentinel" not in repr(failure.value.errors())
    assert "credential-sentinel" not in failure.value.json()


def test_operator_policy_validation_does_not_expose_raw_dsn() -> None:
    with pytest.raises(ValidationError, match="S3 settings require the S3 content backend") as failure:
        OperatorSettings(
            _env_file=None,
            connector_store="postgresql",
            connector_store_postgresql_dsn="postgresql://umbod:credential-sentinel@db/umbod",
            filesystem_s3_bucket="unused-bucket",
        )

    assert "credential-sentinel" not in failure.value.json()


@pytest.mark.parametrize("dsn", ["", "   "])
def test_operator_postgresql_selection_requires_a_nonblank_dsn(
    monkeypatch: pytest.MonkeyPatch, dsn: str,
) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "postgresql")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", dsn)

    with pytest.raises(ValidationError, match="UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN"):
        build_app_config(OperatorSettings(_env_file=None))
