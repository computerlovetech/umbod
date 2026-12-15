import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from umbod.config import AppConfig
from tests.support.configuration import in_memory_app_settings
from umbod.rest.main import create_app

from tests.support.connector_plugins import SlackConnectorPlugin, TestConnectorPlugin

@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    return TestClient(create_app(
        settings=AppConfig(
            rest={"metrics_enabled": False},
            connector_store={"type": "inmemory"},
            admin_authentication={"mode": "simulation", "simulated_admin": True},
        ),
        connector_registrations=[TestConnectorPlugin.registration()],
    ))


def test_api_consumer_views_available_connector_with_agent_facing_tools(client: TestClient) -> None:
    response = client.get("/api/admin/connectors/native/test/capabilities?include=tools")

    assert response.status_code == 200
    body = response.json()
    assert body["connector_id"] == "test"
    assert {tool["name"] for tool in body["tools"]} == {"get_default_response", "echo"}
    assert "api_key" not in json.dumps(body)

    echo_tool = _tool_by_operation_name(body, "echo")
    assert echo_tool["name"] == "echo"
    assert echo_tool["title"] == "Echo"
    assert echo_tool["description"] == "Echo a message through the configured Test Connector."
    assert echo_tool["input_schema"] == {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "Message to echo through the Test Connector.",
            }
        },
        "required": ["message"],
    }


def test_capabilities_distinguish_present_and_absent_output_schema(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    registration = copy.deepcopy(TestConnectorPlugin.registration())
    descriptions = registration["tool_descriptions"]
    descriptions[0]["output_schema_status"] = "present"
    descriptions[0]["output_schema"] = {
        "type": "object",
        "properties": {"echoed": {"type": "string"}},
    }
    descriptions[1]["output_schema_status"] = "absent"
    descriptions[1].pop("output_schema", None)
    client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=[registration]))

    response = client.get("/api/admin/connectors/native/test/capabilities?include=tools")

    assert response.status_code == 200
    present = _tool_by_operation_name(response.json(), descriptions[0]["operation_name"])
    absent = _tool_by_operation_name(response.json(), descriptions[1]["operation_name"])
    assert present["output_schema"] == {
        "type": "object",
        "properties": {"echoed": {"type": "string"}},
    }
    assert absent["output_schema"] is None


def test_api_consumer_views_published_connector_status_with_tools(client: TestClient) -> None:
    client.put(
        "/api/admin/connectors/catalog/test/configuration",
        json={
            "configuration": {
                "instance_name": "Demo",
                "api_key": "test-key",
                "default_response": "Hello from test connector",
            }
        },
    )
    client.put("/api/admin/connectors/catalog/test/publication")

    response = client.get("/api/admin/connectors/native/test/capabilities?include=tools")

    assert response.status_code == 200
    body = response.json()
    connectors = client.get("/api/admin/connectors/catalog").json()["connectors"]
    assert next(item for item in connectors if item["id"] == "test")["publication_status"] == "published"
    assert {tool["name"] for tool in body["tools"]} == {"get_default_response", "echo"}


def test_available_connector_tool_without_explicit_label_has_derived_label(
    client: TestClient,
) -> None:
    response = client.get("/api/admin/connectors/native/test/capabilities?include=tools")

    assert response.status_code == 200
    tool = _tool_by_operation_name(response.json(), "get_default_response")
    assert tool["name"] == "get_default_response"
    assert tool["title"] == "Get default response"


def test_unknown_connector_returns_helpful_not_found(client: TestClient) -> None:
    response = client.get("/api/admin/connectors/native/missing/capabilities")

    assert response.status_code == 404
    assert response.json() == {"detail": "Connector not found"}


def test_registered_but_unavailable_connector_returns_helpful_not_found(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    client = TestClient(
        create_app(
            settings=in_memory_app_settings(),
            connector_registrations=[
                TestConnectorPlugin.registration(),
                SlackConnectorPlugin.registration(),
            ]
        )
    )

    response = client.get("/api/admin/connectors/native/slack/capabilities")

    assert response.status_code == 404
    assert response.json() == {
        "detail": "Connector not found"
    }


def _tool_by_operation_name(body: dict[str, Any], operation_name: str) -> dict[str, Any]:
    return next(tool for tool in body["tools"] if tool["name"] == operation_name)
