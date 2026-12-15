import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_plugins import TestConnectorPlugin
from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")

CAPABILITIES = "/api/admin/connectors/native/test/capabilities"
TOOLS = CAPABILITIES + "?include=tools"



def _states(body: dict[str, Any]) -> dict[str, tuple[str, str, int]]:
    return {
        tool["name"]: (tool["activation_status"], tool["invocation_mode"], tool["policy_revision"])
        for tool in body["tools"]
    }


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


def test_openapi_exposes_capabilities_instead_of_inventory_and_activation_routes(client: TestClient) -> None:
    paths = client.get("/api/admin/openapi.json").json()["paths"]
    assert set(paths["/connectors/{connector_kind}/{connector_id}/capabilities"]) == {"get", "patch"}
    assert "/connector-capability-descriptions/{connector_kind}/{connector_id}" not in paths
    assert "/connectors/catalog/{connector_id}" not in paths
    for collection in ("catalog", "mcp", "portable"):
        prefix = f"/connectors/{collection}/{{connector_id}}"
        for section in ("tools", "prompts", "resources"):
            assert f"{prefix}/{section}" not in paths
            assert f"{prefix}/{section}/activation" not in paths
        assert f"{prefix}/tools/{{tool_id}}/activation" not in paths
        assert f"{prefix}/tools/invocation-policy" not in paths


def test_admin_lists_connector_tools_with_disabled_default_activation(client: TestClient) -> None:
    response = client.get(TOOLS)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"connector_kind", "connector_id", "tools_status", "discovered_at", "tools"}
    assert body["connector_kind"] == "native" and body["connector_id"] == "test"
    assert body["tools_status"] == "available" and body["discovered_at"] is None
    assert _states(body) == {
        "get_default_response": ("disabled", "direct", 0), "echo": ("disabled", "direct", 0),
    }
    for tool in body["tools"]:
        assert set(tool) == {
            "name", "title", "description", "input_schema", "output_schema",
            "activation_status", "invocation_mode", "policy_revision",
        }
        assert isinstance(tool["input_schema"], dict)
        assert tool["output_schema"] is None or isinstance(tool["output_schema"], dict)


@pytest.mark.parametrize("names", [("echo",), ("echo", "get_default_response")])
def test_admin_enables_only_selected_connector_tools(client: TestClient, names: tuple[str, ...]) -> None:
    response = client.patch(TOOLS, json={"operations": [activate("tool", name, "enabled") for name in names]})
    assert response.status_code == 200
    assert response.json() == client.get(TOOLS).json()
    assert _states(response.json()) == {
        name: ("enabled" if name in names else "disabled", "direct", 0)
        for name in ("get_default_response", "echo")
    }


def test_native_capabilities_support_partial_and_combined_updates(client: TestClient) -> None:
    policy_only = client.patch(TOOLS, json={"operations": [invocation_policy("echo", "ask", 0)]})
    activation_only = client.patch(TOOLS, json={"operations": [activate("tool", "echo", "enabled")]})
    combined = client.patch(TOOLS, json={"operations": [
        activate("tool", "echo", "disabled"), invocation_policy("echo", "direct", 1),
    ]})
    assert _states(policy_only.json())["echo"] == ("disabled", "ask", 1)
    assert _states(activation_only.json())["echo"] == ("enabled", "ask", 1)
    assert _states(combined.json())["echo"] == ("disabled", "direct", 2)


def test_native_revision_conflict_and_unknown_policy_preserve_all_capabilities(client: TestClient) -> None:
    direct = client.patch(CAPABILITIES, json={"operations": [invocation_policy("echo", "direct", 0)]})
    assert _states(direct.json())["echo"] == ("disabled", "direct", 0)
    changes = [
        activate("tool", "echo", "enabled"),
        {"operation": "set_capability_description", "description": "Revised", "expected_revision": 0},
    ]
    stale = client.patch(CAPABILITIES, json={"operations": [*changes, invocation_policy("echo", "ask", 1)]})
    assert stale.status_code == 409
    assert stale.json() == {"code": "invocation_policy_revision_conflict", "conflicts": [
        {"tool_id": "echo", "expected_revision": 1, "current_mode": "direct", "current_revision": 0},
    ]}
    assert client.get(CAPABILITIES).json() == direct.json()
    unknown = client.patch(CAPABILITIES, json={"operations": [*changes, invocation_policy("missing", "ask", 0)]})
    assert unknown.status_code == 404
    assert client.get(CAPABILITIES).json() == direct.json()


@pytest.mark.parametrize("item", [
    {"tool_id": "echo"}, invocation_policy("echo", "ask", -1),
    {**invocation_policy("echo", "ask", 0), "capability_kind": "prompt"},
    {key: value for key, value in invocation_policy("echo", "ask", 0).items() if key != "mode"},
    {key: value for key, value in invocation_policy("echo", "ask", 0).items() if key != "expected_revision"},
])
def test_native_activation_route_rejects_malformed_partial_items(client: TestClient, item: dict[str, Any]) -> None:
    response = client.patch(TOOLS, json={"operations": [item]})
    assert response.status_code == 422


def test_admin_bulk_update_leaves_omitted_tools_unchanged(client: TestClient) -> None:
    client.patch(
        TOOLS,
        json={"operations": [activate("tool", "get_default_response", "enabled")]},
    )

    response = client.patch(
        TOOLS,
        json={"operations": [activate("tool", "echo", "enabled")]},
    )

    assert response.status_code == 200
    tools_response = client.get(TOOLS)
    assert (
        _states(tools_response.json())["get_default_response"][0]
        == "enabled"
    )


def test_admin_bulk_update_rejects_empty_tools(client: TestClient) -> None:
    response = client.patch(TOOLS, json={"operations": []})

    assert response.status_code == 422


def test_admin_bulk_update_rejects_duplicate_operation_names(client: TestClient) -> None:
    response = client.patch(
        TOOLS,
        json={
            "operations": [
                activate("tool", "echo", "enabled"),
                activate("tool", "echo", "disabled"),
            ]
        },
    )

    assert response.status_code == 422


def test_admin_bulk_update_unknown_tool_writes_nothing(client: TestClient) -> None:
    response = client.patch(
        TOOLS,
        json={
            "operations": [
                activate("tool", "echo", "enabled"),
                activate("tool", "missing", "enabled"),
            ]
        },
    )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "capability_not_found"}}
    tools_response = client.get(TOOLS)
    assert _states(tools_response.json())["echo"][0] == "disabled"


def test_admin_bulk_update_emits_events_only_for_changes_in_request_order(
    client: TestClient,
) -> None:
    client.patch(
        TOOLS,
        json={"operations": [activate("tool", "echo", "enabled")]},
    )
    initial_events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()
    response = client.patch(
        TOOLS,
        json={
            "operations": [
                activate("tool", "echo", "enabled"),
                activate("tool", "get_default_response", "enabled"),
            ]
        },
    )
    events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()

    assert response.status_code == 200
    assert len(events) == len(initial_events) + 1
    assert events[-1]["event"]["metadata"] == {
        "connector_kind": "native",
        "connector_id": "test",
        "capability_kind": "tool",
        "capability_key": "get_default_response",
    }


def test_admin_disables_one_connector_tool(client: TestClient) -> None:
    client.patch(TOOLS, json={"operations": [activate("tool", "echo", "enabled")]}).raise_for_status()
    response = client.patch(TOOLS, json={"operations": [activate("tool", "echo", "disabled")]})
    assert response.status_code == 200
    assert response.json() == client.get(TOOLS).json()
    assert _states(response.json())["echo"] == ("disabled", "direct", 0)


def test_admin_enable_and_disable_emit_metadata_only_tool_activation_events(
    client: TestClient,
) -> None:
    enable_response = client.patch(
        TOOLS,
        json={"operations": [activate("tool", "echo", "enabled")]},
    )
    disable_response = client.patch(
        TOOLS,
        json={"operations": [activate("tool", "echo", "disabled")]},
    )

    events_response = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    )

    assert enable_response.status_code == 200
    assert disable_response.status_code == 200
    assert events_response.status_code == 200
    assert [stream_event["event"]["event_type"] for stream_event in events_response.json()] == [
        "connector.capability_activation.changed",
        "connector.capability_activation.changed",
    ]
    assert [stream_event["event"]["metadata"] for stream_event in events_response.json()] == [
        {
            "connector_kind": "native",
            "connector_id": "test",
            "capability_kind": "tool",
            "capability_key": "echo",
        },
        {
            "connector_kind": "native",
            "connector_id": "test",
            "capability_kind": "tool",
            "capability_key": "echo",
        },
    ]
    assert [stream_event["event"]["subject"] for stream_event in events_response.json()] == [
        "connector:native:test:tool:echo",
        "connector:native:test:tool:echo",
    ]
    assert all(
        "status" not in stream_event["event"]["metadata"] for stream_event in events_response.json()
    )
    assert all(
        "activation_status" not in stream_event["event"]["metadata"]
        for stream_event in events_response.json()
    )


def test_default_and_repeated_includes_project_get_and_patch_identically(client: TestClient) -> None:
    full = client.get(CAPABILITIES).json()
    assert set(full) == {
        "connector_kind", "connector_id", "tools", "tools_status", "discovered_at",
        "prompts", "resources", "description",
    }
    assert client.get(CAPABILITIES + "?include=tools&include=prompts&include=resources&include=description").json() == full
    selected = CAPABILITIES + "?include=prompts&include=description"
    expected = {key: full[key] for key in ("connector_kind", "connector_id", "prompts", "description")}
    assert client.get(selected).json() == expected
    response = client.patch(selected, json={"operations": [activate("tool", "echo", "enabled")]})
    assert response.status_code == 200
    assert response.json() == expected
    assert _states(client.get(TOOLS).json())["echo"] == ("enabled", "direct", 0)


@pytest.mark.parametrize("section", ["tools", "permissions"])
def test_invalid_projection_does_not_mutate_tools(client: TestClient, section: str) -> None:
    invalid = TOOLS + f"&include={section}"
    assert client.get(invalid).status_code == 422
    enable = activate("tool", "echo", "enabled")
    assert client.patch(invalid, json={"operations": [enable]}).status_code == 422
    assert _states(client.get(TOOLS).json())["echo"] == ("disabled", "direct", 0)


def test_permission_operations_cannot_be_mixed_with_tool_changes(client: TestClient) -> None:
    enable = activate("tool", "echo", "enabled")
    permission = {"operation": "update_group_permissions", "group_id": "admin", "connector_status": "enabled"}
    assert client.patch(TOOLS, json={"operations": [enable, permission]}).status_code == 422
    assert _states(client.get(TOOLS).json())["echo"] == ("disabled", "direct", 0)


def test_admin_cannot_list_tools_for_unknown_connector(client: TestClient) -> None:
    response = client.get("/api/admin/connectors/native/missing/capabilities")

    assert response.status_code == 404
    assert response.json() == {"detail": "Connector not found"}


def test_admin_cannot_enable_unknown_connector_tool(client: TestClient) -> None:
    response = client.patch(
        TOOLS,
        json={"operations": [activate("tool", "missing_tool", "enabled")]},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "capability_not_found"}}
