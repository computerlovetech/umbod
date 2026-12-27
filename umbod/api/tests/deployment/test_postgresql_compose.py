import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest


APP_ROOT = Path(__file__).parents[3]
BASE_FILE = "docker-compose.yml"
POSTGRESQL_OVERLAY = "docker-compose.postgresql.yml"
PASSWORD_SETTING = "UMBOD_POSTGRESQL_PASSWORD"
DUMMY_PASSWORD = "render-only:@/?%#!"
DSN_SETTING = "UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN"
SCHEMA_SETTING = "UMBOD_CONNECTOR_STORE_POSTGRESQL_SCHEMA"


def _render_compose(
    settings: dict[str, str], *files: str
) -> subprocess.CompletedProcess[str]:
    environment = {
        name: os.environ[name]
        for name in ("PATH", "HOME", "DOCKER_CONFIG", "SYSTEMROOT")
        if name in os.environ
    }
    file_options = [option for file in files for option in ("-f", file)]
    return subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            *file_options,
            "config",
            "--format",
            "json",
        ],
        cwd=APP_ROOT,
        env={**environment, "UMBOD_ROOT_SECRET": "render-only-root-secret", **settings},
        check=False,
        capture_output=True,
        text=True,
    )


def _configuration_json(settings: dict[str, str], *files: str) -> str:
    result = _render_compose(settings, *files)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.fixture(scope="module")
def bundled_configuration_json() -> str:
    settings = {
        PASSWORD_SETTING: DUMMY_PASSWORD,
        "UMBOD_CONNECTOR_STORE": "inmemory",
        DSN_SETTING: "postgresql://external.example.test/other",
        SCHEMA_SETTING: "other",
        "UMBOD_MCP_MESSAGING_TRANSPORT": "http",
    }
    return _configuration_json(settings, BASE_FILE, POSTGRESQL_OVERLAY)


@pytest.fixture
def bundled_configuration(bundled_configuration_json: str) -> dict[str, Any]:
    return json.loads(bundled_configuration_json)


@pytest.mark.parametrize("packages", [[], [{"name": "sample", "dist_info": "/opt/sample-1.dist-info", "directories": ["sample"]}]])
def test_compose_shares_derived_image_and_exact_selection(packages: list[dict[str, Any]]) -> None:
    document = json.dumps({"generation": 2, "packages": packages})
    image = "registry.example.test/derived:2"
    settings = {"UMBOD_CORE_IMAGE": image, "UMBOD_INSTALLED_CONNECTORS": document}
    services = json.loads(_configuration_json(settings, BASE_FILE))["services"]
    for service in ("api", "mcp"):
        worker = services[service]
        assert worker["image"] == image
        assert worker["environment"]["UMBOD_INSTALLED_CONNECTORS"] == document
        assert "PYTHONPATH" not in worker["environment"]
        assert not worker.get("configs")
        assert [volume["target"] for volume in worker["volumes"]] == ["/app/data"]
    assert "UMBOD_INSTALLED_CONNECTORS" not in services["frontend"]["environment"]


def test_base_compose_keeps_shared_sqlite_without_postgresql_settings() -> None:
    configuration = json.loads(_configuration_json({}, BASE_FILE))
    services = configuration["services"]

    assert "postgresql" not in services
    assert set(configuration["volumes"]) == {"umbod-data"}
    for service in ("api", "mcp"):
        environment = services[service]["environment"]
        assert services[service]["image"] == "umbod"
        assert environment.get("UMBOD_INSTALLED_CONNECTORS") is None
        assert not services[service].get("configs")
        assert environment["UMBOD_DEPLOYMENT_MODE"] == "standalone"
        assert environment["UMBOD_CONNECTOR_STORE"] == "sqlite"
        assert environment["UMBOD_MCP_MESSAGING_TRANSPORT"] == "sql"
        assert environment.get(DSN_SETTING) is None
        assert environment.get(SCHEMA_SETTING) is None
        assert "PGPASSWORD" not in environment
        assert {"source": "umbod-data", "target": "/app/data"}.items() <= (
            services[service]["volumes"][0].items()
        )


def test_base_compose_passes_external_postgresql_settings_only_to_api_and_mcp() -> None:
    settings = {
        "UMBOD_DEPLOYMENT_MODE": "cluster",
        "UMBOD_FILESYSTEM_CONTENT_BACKEND": "s3",
        "UMBOD_FILESYSTEM_S3_BUCKET": "shared-files",
        "UMBOD_CONNECTOR_STORE": "postgresql",
        DSN_SETTING: "postgresql://umbod:render%40only@external.example.test/umbod",
        SCHEMA_SETTING: "external_schema",
    }
    services = json.loads(_configuration_json(settings, BASE_FILE))["services"]

    assert "postgresql" not in services
    for service in ("api", "mcp"):
        environment = services[service]["environment"]
        assert settings.items() <= environment.items()
        assert environment["UMBOD_MCP_MESSAGING_TRANSPORT"] == "sql"
    assert settings[DSN_SETTING] not in json.dumps(services["frontend"])
    assert {DSN_SETTING, SCHEMA_SETTING}.isdisjoint(services["frontend"]["environment"])


def test_postgresql_overlay_overrides_client_settings_and_uses_one_separate_password(
    bundled_configuration: dict[str, Any],
) -> None:
    services = bundled_configuration["services"]
    expected = {
        "UMBOD_CONNECTOR_STORE": "postgresql",
        DSN_SETTING: "postgresql://umbod@postgresql/umbod",
        SCHEMA_SETTING: "public",
        "UMBOD_MCP_MESSAGING_TRANSPORT": "sql",
        "PGPASSWORD": DUMMY_PASSWORD,
    }
    for service in ("api", "mcp"):
        assert expected.items() <= services[service]["environment"].items()
    assert services["postgresql"]["environment"] == {
        "POSTGRES_DB": "umbod",
        "POSTGRES_USER": "umbod",
        "POSTGRES_PASSWORD": DUMMY_PASSWORD,
    }
    assert DUMMY_PASSWORD not in json.dumps(services["frontend"])
    assert {*expected, PASSWORD_SETTING, "POSTGRES_PASSWORD"}.isdisjoint(
        services["frontend"]["environment"]
    )


def test_postgresql_overlay_keeps_database_private_and_gates_startup_on_health(
    bundled_configuration: dict[str, Any],
) -> None:
    services = bundled_configuration["services"]
    database = services["postgresql"]

    assert database["image"] == "postgres:19"
    assert not database.get("ports")
    assert set(database["networks"]) == {"persistence"}
    assert bundled_configuration["networks"]["persistence"]["internal"] is True
    assert "persistence" not in services["frontend"]["networks"]
    assert {"default", "persistence"} <= services["api"]["networks"].keys()
    assert {"default", "persistence"} <= services["mcp"]["networks"].keys()
    assert database["healthcheck"]["test"][:2] == ["CMD", "pg_isready"]
    assert services["api"]["depends_on"]["postgresql"]["condition"] == "service_healthy"
    assert services["mcp"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert set(bundled_configuration["volumes"]) == {
        "umbod-data",
        "umbod-postgresql-data",
    }
    assert {
        "type": "volume",
        "source": "umbod-postgresql-data",
        "target": "/var/lib/postgresql",
    }.items() <= database["volumes"][0].items()
    for service in ("api", "mcp"):
        assert {"source": "umbod-data", "target": "/app/data"}.items() <= (
            services[service]["volumes"][0].items()
        )


@pytest.mark.parametrize(
    "settings", [{}, {PASSWORD_SETTING: ""}], ids=["missing", "empty"]
)
def test_postgresql_overlay_requires_nonempty_password(
    settings: dict[str, str],
) -> None:
    result = _render_compose(settings, BASE_FILE, POSTGRESQL_OVERLAY)

    assert result.returncode != 0
    assert PASSWORD_SETTING in result.stderr
