from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from pydantic import SecretStr

from tests.persistence_runtime import create_inmemory_runtime
from umbod.config import PostgreSQLConnectorStoreConfig
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_BASE = "/api/admin/system-settings"


@pytest.fixture
def durable_client(jwt_settings: APISettings, admin_headers: dict[str, str]) -> Iterator[TestClient]:
    jwt_settings.connector_store = PostgreSQLConnectorStoreConfig(dsn=SecretStr("dbname=umbod"))
    factories = ConnectorApiDependencyFactories.from_settings(jwt_settings, create_inmemory_runtime(), [])
    with TestClient(create_app_with_dependency_factories(factories), headers=admin_headers) as client:
        yield client


def test_durable_discovery_lists_all_namespaces_in_order(durable_client: TestClient) -> None:
    assert durable_client.get(_BASE).json() == {"items": [
        {"namespace": "filesystem"}, {"namespace": "filesystem-mcp"}, {"namespace": "portable-connectors"},
    ]}


def test_durable_store_allows_filesystem_mcp_set_only(durable_client: TestClient) -> None:
    path = _BASE + "/filesystem-mcp"
    initial = durable_client.get(path).json()
    assert initial["namespace"] == "filesystem-mcp"
    assert initial["settings"] == [{
        "key": "enabled", "schema": {"type": "boolean"}, "value": True,
        "source": "built_in_default", "available_actions": ["set"],
    }]
    changed = durable_client.patch(path, json={
        "expected_revision": initial["revision"],
        "operations": [{"operation": "set", "key": "enabled", "value": False}],
    })
    assert changed.status_code == 200
    assert changed.headers["Cache-Control"] == "no-store"
    assert changed.json()["settings"] == [
        {**initial["settings"][0], "value": False, "source": "admin_override"}
    ]
    assert durable_client.get(path).json() == changed.json()
    reset = durable_client.patch(path, json={
        "expected_revision": changed.json()["revision"],
        "operations": [{"operation": "reset", "key": "enabled"}],
    })
    assert reset.status_code == 422
    assert durable_client.get(path).json() == changed.json()


def test_static_providers_are_not_settings_namespaces(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    providers = _BASE + "/internal-providers"
    assert "providers" in client.get(providers, headers=admin_headers).json()
    assert client.patch(providers, headers=admin_headers, content="{").status_code == 405
    mappings = _BASE + "/provider-group-mappings"
    snapshot = client.get(mappings, headers=admin_headers).json()
    assert "mappings" in snapshot
    change = {"operation": "set", "expected_revision": snapshot["revision"], "mappings": []}
    assert client.patch(mappings, headers=admin_headers, json=change).status_code == 200


def test_mounted_openapi_describes_namespace_responses_and_sanitized_errors(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    schema = client.get("/api/admin/openapi.json", headers=admin_headers).json()
    paths = schema["paths"]
    models = schema["components"]["schemas"]
    assert "/system-settings/filesystem/mcp" not in paths
    assert "/system-settings/filesystem" not in paths
    assert "/system-settings/portable-connectors" not in paths
    discovery = paths["/system-settings"]["get"]["responses"]
    assert discovery["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/NamespaceList")
    namespace = paths["/system-settings/{namespace}"]
    for method in ("get", "patch"):
        responses = namespace[method]["responses"]
        for status, model in {
            "200": "NamespaceResponse", "401": "SettingsAuthError", "403": "SettingsAuthError",
            "404": "UnknownNamespace", "409": "SettingsConflict",
            "422": "InvalidSettingsRequest", "503": "SettingsStorageError",
        }.items():
            assert responses[status]["content"]["application/json"]["schema"] == {"$ref": f"#/components/schemas/{model}"}
    assert "schema" in models["SettingResponse"]["required"]
    assert "value_schema" not in models["SettingResponse"]["properties"]
    conflicts = models["SettingsConflict"]["properties"]["detail"]["anyOf"]
    assert {"$ref": "#/components/schemas/RevisionConflict"} in conflicts
    assert any(option.get("const") == "MCP filesystem settings require a shared persistent store." for option in conflicts)


def test_mounted_openapi_requires_conditional_discriminated_operations(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    schema = client.get("/api/admin/openapi.json", headers=admin_headers).json()
    models = schema["components"]["schemas"]
    namespace = schema["paths"]["/system-settings/{namespace}"]
    request = namespace["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert request["$ref"] == "#/components/schemas/SettingsPatch"
    patch = models["SettingsPatch"]
    assert set(patch["required"]) == {"expected_revision", "operations"}
    assert patch["properties"]["expected_revision"]["minLength"] == 1
    operations = patch["properties"]["operations"]
    assert operations["minItems"] == 1
    assert operations["items"]["discriminator"]["propertyName"] == "operation"
    assert set(operations["items"]["discriminator"]["mapping"]) == {"set", "reset"}
    assert models["SetSettingRequest"]["properties"]["value"]["type"] == "boolean"
    assert "value" not in models["ResetSettingRequest"]["properties"]
    for name in ("SettingsPatch", "SetSettingRequest", "ResetSettingRequest"):
        assert models[name]["additionalProperties"] is False
