import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.connector_plugins import TestConnectorPlugin, check_configuration
from tests.support.connector_plugins import TestConnectorAdminConfiguration as ConnectorSettings
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest) -> TestClient:
    registration = dict(TestConnectorPlugin.registration())
    if getattr(request, "param", "") == "revoked":
        accepted = True

        def revoked_after_save(configuration: ConnectorSettings) -> bool | ConnectorConfigurationCheckResult:
            nonlocal accepted
            if accepted:
                accepted = False
                return True
            return check_configuration(configuration)

        registration["configuration_check"] = revoked_after_save
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}))
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    return TestClient(create_app(
        settings=AppConfig(
            rest={"metrics_enabled": False},
            connector_store={"type": "inmemory"},
            admin_authentication={"mode": "simulation", "simulated_admin": True},
        ),
        connector_registrations=[registration],
    ))


def test_connector_list_shows_unconfigured_status_and_no_publication_actions(
    client: TestClient,
) -> None:
    response = client.get("/api/admin/connectors/inventory?kind=native")

    assert response.status_code == 200
    assert set(response.json()["items"][0]["connectors"][0]) == {
        "id",
        "display_name",
        "description",
        "extension",
        "publication_status",
        "available_actions",
    }
    assert response.json()["items"][0] == {
        "kind": "native",
        "status": "available",
        "connectors": [
            {
                "id": "test",
                "display_name": "Test Connector",
                "description": "Provides a simple connector for validating configuration and MCP publishing flows",
                "extension": {"source": "built-in"},
                "publication_status": "unconfigured",
                "available_actions": ["configure"],
            }
        ]
    }


def test_capability_description_override_changes_emit_sanitized_durable_events(
    client: TestClient,
) -> None:
    set_response = client.patch(
        "/api/admin/connectors/native/test/capabilities?include=description",
        json={"operations": [{
            "operation": "set_capability_description",
            "description": "Find deliberately renamed test capabilities",
            "expected_revision": 0,
        }]},
    )

    assert set_response.status_code == 200
    clear_response = client.patch(
        "/api/admin/connectors/native/test/capabilities?include=description",
        json={"operations": [{"operation": "use_system_capability_description", "expected_revision": 1}]},
    )
    assert clear_response.status_code == 200
    events_response = client.get(
        "/system/events",
        params={
            "after_sequence": 0,
            "limit": 100,
            "event_type": "connector.capability_description_override.changed",
        },
    )
    assert events_response.status_code == 200
    events = events_response.json()
    assert [event["event"]["metadata"] for event in events] == [
        {"connector_kind": "native", "connector_id": "test", "action": "set", "revision": "1"},
        {"connector_kind": "native", "connector_id": "test", "action": "clear", "revision": "2"},
    ]
    serialized_events = str(events)
    assert "Find deliberately" not in serialized_events
    assert "api_key" not in serialized_events
    assert "operation_name" not in serialized_events


@pytest.mark.parametrize("kind", ["catalog", "mcp", "unknown"])
def test_publication_rejects_invalid_connector_kinds(client: TestClient, kind: str) -> None:
    response = client.post(f"/api/admin/connectors/{kind}/test/publish")

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_publication_request"}}


@pytest.mark.parametrize("action", ["publish", "unpublish"])
def test_native_publication_rejects_nonempty_bodies_without_changing_status(client: TestClient, action: str) -> None:
    configured = client.put(
        "/api/admin/connectors/native/test/configuration",
        json={"configuration": {"instance_name": "Demo", "api_key": "test-key", "default_response": "Hello"}},
    )
    assert configured.status_code == 200
    if action == "unpublish":
        assert client.post("/api/admin/connectors/native/test/publish").status_code == 200

    response = client.post(f"/api/admin/connectors/native/test/{action}", json={})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "publication_body_not_allowed"}}
    connector = client.get("/api/admin/connectors/inventory?kind=native").json()["items"][0]["connectors"][0]
    assert connector["publication_status"] == ("draft" if action == "publish" else "published")


def test_admin_saves_valid_configuration_as_draft_and_can_publish_it(client: TestClient) -> None:
    configuration_response = client.put(
        "/api/admin/connectors/native/test/configuration",
        json={
            "configuration": {
                "instance_name": "Demo",
                "api_key": "test-key",
                "default_response": "Hello from test connector",
            }
        },
    )

    list_response = client.get("/api/admin/connectors/inventory?kind=native")
    publish_response = client.post("/api/admin/connectors/native/test/publish")
    published_list_response = client.get("/api/admin/connectors/inventory?kind=native")
    system_events_response = client.get("/system/events?after_sequence=0&limit=100")
    publication_system_events_response = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.publication.changed"
    )
    configuration_system_events_response = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.configuration.changed"
    )

    assert configuration_response.status_code == 200
    assert list_response.status_code == 200
    assert list_response.json()["items"][0]["connectors"][0]["publication_status"] == "draft"
    assert list_response.json()["items"][0]["connectors"][0]["available_actions"] == ["configure", "publish"]
    assert publish_response.status_code == 200
    assert publish_response.json() == {
        "connector_id": "test",
        "publication_status": "published",
    }
    assert published_list_response.json()["items"][0]["connectors"][0]["publication_status"] == "published"
    assert published_list_response.json()["items"][0]["connectors"][0]["available_actions"] == [
        "configure",
        "unpublish",
    ]
    assert system_events_response.status_code == 200
    assert [event["event"]["event_type"] for event in system_events_response.json()] == [
        "connector.configuration.changed",
        "connector.publication.changed",
    ]
    assert publication_system_events_response.status_code == 200
    assert publication_system_events_response.json()[0]["event"] == {
        "event_type": "connector.publication.changed",
        "subject": "connector:test",
        "metadata": {"connector_id": "test", "state": "published"},
        "occurred_at": publication_system_events_response.json()[0]["event"]["occurred_at"],
    }
    assert configuration_system_events_response.status_code == 200
    assert configuration_system_events_response.json()[0]["event"] == {
        "event_type": "connector.configuration.changed",
        "subject": "connector:test",
        "metadata": {"connector_id": "test"},
        "occurred_at": configuration_system_events_response.json()[0]["event"]["occurred_at"],
    }


def test_rejected_update_keeps_published_configuration(client: TestClient) -> None:
    url = "/api/admin/connectors/native/test/configuration"
    fields = {"instance_name": "Demo", "default_response": "Hello"}
    saved = client.put(url, json={"configuration": {**fields, "api_key": "test-key"}}).raise_for_status()
    client.post("/api/admin/connectors/native/test/publish").raise_for_status()

    rejected = client.put(url, json={"configuration": {**fields, "api_key": "invalid-key"}})

    assert rejected.status_code == 422
    assert client.get(url).json() == saved.json()
    assert client.get("/api/admin/connectors/inventory/native/test").json()["publication_status"] == "published"


def test_admin_unpublishes_connector_and_keeps_configuration_for_later_publishing(
    client: TestClient,
) -> None:
    client.put(
        "/api/admin/connectors/native/test/configuration",
        json={
            "configuration": {
                "instance_name": "Demo",
                "api_key": "test-key",
                "default_response": "Hello from test connector",
            }
        },
    )
    client.post("/api/admin/connectors/native/test/publish")

    unpublish_response = client.post("/api/admin/connectors/native/test/unpublish")
    list_response = client.get("/api/admin/connectors/inventory?kind=native")
    configuration_response = client.get("/api/admin/connectors/native/test/configuration")
    publication_events_response = client.get(
        "/system/events?after_sequence=2&limit=100&event_type=connector.publication.changed"
    )

    assert unpublish_response.status_code == 200
    assert unpublish_response.json() == {
        "connector_id": "test",
        "publication_status": "unpublished",
    }
    assert list_response.json()["items"][0]["connectors"][0]["publication_status"] == "unpublished"
    assert list_response.json()["items"][0]["connectors"][0]["available_actions"] == ["configure", "publish"]
    assert configuration_response.json()["configured_secrets"] == ["api_key"]
    assert configuration_response.json()["values"] == {
        "instance_name": "Demo",
        "default_response": "Hello from test connector",
    }
    assert publication_events_response.status_code == 200
    assert publication_events_response.json()[0]["event"] == {
        "event_type": "connector.publication.changed",
        "subject": "connector:test",
        "metadata": {"connector_id": "test", "state": "unpublished"},
        "occurred_at": publication_events_response.json()[0]["event"]["occurred_at"],
    }


@pytest.mark.parametrize("client", ["revoked"], indirect=True)
def test_publish_is_blocked_when_saved_configuration_fails_connector_check(
    client: TestClient,
) -> None:
    client.put(
        "/api/admin/connectors/native/test/configuration",
        json={
            "configuration": {
                "instance_name": "Demo",
                "api_key": "revoked-key",
                "default_response": "Hello",
            }
        },
    ).raise_for_status()

    publish_response = client.post("/api/admin/connectors/native/test/publish")
    list_response = client.get("/api/admin/connectors/inventory?kind=native")

    assert publish_response.status_code == 422
    assert publish_response.json() == {
        "valid": False,
        "message": 'Test Connector API key must be "test-key" before publishing.',
        "field_messages": {"api_key": 'Use "test-key" for the local Test Connector.'},
    }
    assert list_response.json()["items"][0]["connectors"][0]["publication_status"] == "draft"
