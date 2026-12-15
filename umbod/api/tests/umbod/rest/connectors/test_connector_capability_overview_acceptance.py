import json
from pathlib import Path
from typing import Any, Literal, cast


import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    ProbeCapabilities,
    ScriptedDownstreamMcpProbe,
)
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_connector_probe
from tests.support.configuration import in_memory_app_settings
from umbod.rest.main import create_app

from umbod.rest.settings import APISettings
from tests.support.connector_plugins import TestConnectorPlugin

@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


@pytest.fixture
def native_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> TestClient:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    registration = TestConnectorPlugin.registration()
    registration["prompt_descriptions"] = [
        {
            "name": "summarize",
            "description": "Summarize an article.",
            "arguments": [
                {
                    "name": "article_id",
                    "description": "Article identifier.",
                    "required": True,
                }
            ],
        }
    ]
    registration["resource_descriptions"] = [
        {
            "kind": "resource",
            "name": "Guide",
            "description": "Knowledge guide.",
            "uri": "kb://guide",
        },
        {
            "kind": "resource_template",
            "name": "Article",
            "description": "Knowledge article.",
            "uri": "kb://articles/{article_id}",
        },
    ]
    client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=[registration]))
    return client


@pytest.fixture
def downstream_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, str]:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    settings = APISettings(
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
    )
    app = create_app(settings=settings, connector_registrations=[])
    probe = ScriptedDownstreamMcpProbe(
        (
            ProbeCapabilities(
                capabilities=DiscoveredCapabilities(tools=()),
                endpoint_url="https://example.test/mcp",
            ),
        )
    )

    def probe_override() -> ScriptedDownstreamMcpProbe:
        return probe

    admin_app = cast(FastAPI, next(route.app for route in app.routes if route.path == "/api/admin"))
    admin_app.dependency_overrides[get_downstream_connector_probe] = probe_override
    client = TestClient(app)
    payload: dict[str, Any] = {
        "metadata": {
            "display_name": "Knowledge Base",
            "capability_description": "Read knowledge base content",
            "public_path": "/mcp/proxies/knowledge-base",
        },
        "configuration": {
            "endpoint_url": "https://example.test/mcp",
            "auth_mode": "static_bearer",
            "bearer_token": "secret",
        },
    }
    connector_id = client.post("/api/admin/connectors/mcp", json=payload).json()["connector_id"]
    return client, connector_id


def test_programmed_connector_prompt_catalog_exposes_metadata_separately(
    native_client: TestClient,
) -> None:
    response = native_client.get("/api/admin/connectors/native/test/capabilities?include=prompts")

    assert response.status_code == 200
    assert response.json() == {
        "prompts": [
            {
                "name": "summarize",
                "description": "Summarize an article.",
                "arguments": [
                    {
                        "name": "article_id",
                        "description": "Article identifier.",
                        "required": True,
                    }
                ],
                "activation_status": "disabled",
            }
        ],
        "connector_kind": "native",
        "connector_id": "test",
    }
    assert "tools" not in response.json()


def test_programmed_connector_resource_catalog_distinguishes_templates(
    native_client: TestClient,
) -> None:
    response = native_client.get("/api/admin/connectors/native/test/capabilities?include=resources")

    assert response.status_code == 200
    assert {item["kind"] for item in response.json()["resources"]} == {
        "resource",
        "resource_template",
    }
    assert "tools" not in response.json()


@pytest.mark.parametrize("capability_kind", ["prompts", "resources"])
def test_new_proxied_connector_has_empty_read_only_capability_catalogs(
    downstream_client: tuple[TestClient, str], capability_kind: Literal["prompts", "resources"]
) -> None:
    client, connector_id = downstream_client

    response = client.get(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include={capability_kind}")

    assert response.status_code == 200
    assert response.json()[capability_kind] == []
    assert set(response.json()) == {"connector_id", "connector_kind", capability_kind}
    assert "tools" not in response.json()
