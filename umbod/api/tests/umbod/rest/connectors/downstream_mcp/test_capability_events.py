from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support.capability_operations import activate, invocation_policy
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate, PromptArgument,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoveredCapabilities, DiscoveredCapabilityTool

from .connector_http import connector_payload, downstream_client


@pytest.fixture
def mixed() -> Iterator[tuple[TestClient, str]]:
    catalog = DiscoveredCapabilities(
        tools=tuple(
            DiscoveredCapabilityTool(name=name, title=name.title(), description=name, input_schema={"type": "object"})
            for name in ("echo", "lookup")
        ),
        prompts=(DiscoveredPrompt(
            name="summarize", title="Summary", description="Summarize an article.",
            arguments=(PromptArgument(name="article_id", description="Article identifier.", required=True),),
        ),),
        resources=(DiscoveredResource(name="Guide", title="Guide", description="Knowledge guide.", uri="kb://guide"),),
        resource_templates=(DiscoveredResourceTemplate(
            name="Article", title="Article", description="Knowledge article.", uri_template="kb://articles/{article_id}",
        ),),
    )
    with downstream_client(capabilities=catalog) as client:
        created = client.post("/api/admin/connectors/mcp", json=connector_payload()).raise_for_status().json()
        yield client, created["connector_id"]


def _states(body: dict[str, Any]) -> dict[str, tuple[str, str, int]]:
    return {
        tool["name"]: (tool["activation_status"], tool["invocation_mode"], tool["policy_revision"])
        for tool in body["tools"]
    }


def test_admin_lists_connector_tools_with_disabled_default_activation(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    response = client.get(tools_url)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"connector_kind", "connector_id", "tools_status", "discovered_at", "tools"}
    assert body["connector_kind"] == "downstream_mcp" and body["connector_id"] == connector_id
    assert body["tools_status"] == "available" and body["discovered_at"] is not None
    assert _states(body) == {
        "lookup": ("disabled", "direct", 0), "echo": ("disabled", "direct", 0),
    }
    for tool in body["tools"]:
        assert set(tool) == {
            "name", "title", "description", "input_schema", "output_schema",
            "activation_status", "invocation_mode", "policy_revision",
        }
        assert isinstance(tool["input_schema"], dict)
        assert tool["output_schema"] is None or isinstance(tool["output_schema"], dict)


@pytest.mark.parametrize("names", [("echo",), ("echo", "lookup")])
def test_admin_enables_only_selected_connector_tools(mixed: tuple[TestClient, str], names: tuple[str, ...]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    response = client.patch(tools_url, json={"operations": [activate("tool", name, "enabled") for name in names]})
    assert response.status_code == 200
    assert response.json() == client.get(tools_url).json()
    assert _states(response.json()) == {
        name: ("enabled" if name in names else "disabled", "direct", 0)
        for name in ("lookup", "echo")
    }


def test_downstream_revision_conflict_and_unknown_policy_preserve_all_capabilities(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    direct = client.patch(capabilities, json={"operations": [invocation_policy("echo", "direct", 0)]})
    assert _states(direct.json())["echo"] == ("disabled", "direct", 0)
    changes = [
        activate("tool", "echo", "enabled"),
        {"operation": "set_capability_description", "description": "Revised", "expected_revision": 0},
    ]
    stale = client.patch(capabilities, json={"operations": [*changes, invocation_policy("echo", "ask", 1)]})
    assert stale.status_code == 409
    assert stale.json() == {"code": "invocation_policy_revision_conflict", "conflicts": [
        {"tool_id": "echo", "expected_revision": 1, "current_mode": "direct", "current_revision": 0},
    ]}
    assert client.get(capabilities).json() == direct.json()
    unknown = client.patch(capabilities, json={"operations": [*changes, invocation_policy("missing", "ask", 0)]})
    assert unknown.status_code == 404
    assert client.get(capabilities).json() == direct.json()


def test_admin_bulk_update_leaves_omitted_tools_unchanged(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    client.patch(
        tools_url,
        json={"operations": [activate("tool", "lookup", "enabled")]},
    )

    response = client.patch(
        tools_url,
        json={"operations": [activate("tool", "echo", "enabled")]},
    )

    assert response.status_code == 200
    tools_response = client.get(tools_url)
    assert (
        _states(tools_response.json())["lookup"][0]
        == "enabled"
    )


def test_admin_bulk_update_rejects_empty_tools(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    response = client.patch(tools_url, json={"operations": []})

    assert response.status_code == 422


def test_admin_bulk_update_emits_events_only_for_changes_in_request_order(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").raise_for_status()
    client.patch(
        tools_url,
        json={"operations": [activate("tool", "echo", "enabled")]},
    ).raise_for_status()
    initial_events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()
    response = client.patch(
        tools_url,
        json={
            "operations": [
                activate("tool", "echo", "enabled"),
                activate("tool", "lookup", "enabled"),
            ]
        },
    )
    events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()

    assert response.status_code == 200
    assert len(events) == len(initial_events) + 1
    assert events[-1]["event"]["metadata"] == {
        "connector_kind": "downstream_mcp",
        "connector_id": connector_id,
        "capability_kind": "tool",
        "capability_key": "lookup",
    }


def test_admin_disables_one_connector_tool(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    client.patch(tools_url, json={"operations": [activate("tool", "echo", "enabled")]}).raise_for_status()
    response = client.patch(tools_url, json={"operations": [activate("tool", "echo", "disabled")]})
    assert response.status_code == 200
    assert response.json() == client.get(tools_url).json()
    assert _states(response.json())["echo"] == ("disabled", "direct", 0)


def test_admin_enable_and_disable_emit_metadata_only_tool_activation_events(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").raise_for_status()
    enable_response = client.patch(
        tools_url,
        json={"operations": [activate("tool", "echo", "enabled")]},
    )
    disable_response = client.patch(
        tools_url,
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
            "connector_kind": "downstream_mcp",
            "connector_id": connector_id,
            "capability_kind": "tool",
            "capability_key": "echo",
        },
        {
            "connector_kind": "downstream_mcp",
            "connector_id": connector_id,
            "capability_kind": "tool",
            "capability_key": "echo",
        },
    ]
    assert [stream_event["event"]["subject"] for stream_event in events_response.json()] == [
        f"connector:downstream_mcp:{connector_id}:tool:echo",
        f"connector:downstream_mcp:{connector_id}:tool:echo",
    ]
    assert all(
        "status" not in stream_event["event"]["metadata"] for stream_event in events_response.json()
    )
    assert all(
        "activation_status" not in stream_event["event"]["metadata"]
        for stream_event in events_response.json()
    )


def test_default_and_repeated_includes_project_get_and_patch_identically(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    full = client.get(capabilities).json()
    assert set(full) == {
        "connector_kind", "connector_id", "tools", "tools_status", "discovered_at",
        "prompts", "resources", "description",
    }
    assert client.get(capabilities + "?include=tools&include=prompts&include=resources&include=description").json() == full
    selected = capabilities + "?include=prompts&include=description"
    expected = {key: full[key] for key in ("connector_kind", "connector_id", "prompts", "description")}
    assert client.get(selected).json() == expected
    response = client.patch(selected, json={"operations": [activate("tool", "echo", "enabled")]})
    assert response.status_code == 200
    assert response.json() == expected
    assert _states(client.get(tools_url).json())["echo"] == ("enabled", "direct", 0)


@pytest.mark.parametrize("section", ["tools", "permissions"])
def test_invalid_projection_does_not_mutate_tools(mixed: tuple[TestClient, str], section: str) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    invalid = tools_url + f"&include={section}"
    assert client.get(invalid).status_code == 422
    enable = activate("tool", "echo", "enabled")
    assert client.patch(invalid, json={"operations": [enable]}).status_code == 422
    assert _states(client.get(tools_url).json())["echo"] == ("disabled", "direct", 0)


def test_permission_operations_cannot_be_mixed_with_tool_changes(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    tools_url = capabilities + "?include=tools"
    enable = activate("tool", "echo", "enabled")
    permission = {"operation": "update_group_permissions", "group_id": "admin", "connector_status": "enabled"}
    assert client.patch(tools_url, json={"operations": [enable, permission]}).status_code == 422
    assert _states(client.get(tools_url).json())["echo"] == ("disabled", "direct", 0)


def test_prompt_catalog_exposes_metadata_separately(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    response = client.get(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=prompts")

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
        "connector_kind": "downstream_mcp",
        "connector_id": connector_id,
    }
    assert "tools" not in response.json()


def test_resource_catalog_distinguishes_templates(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    response = client.get(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=resources")

    assert response.status_code == 200
    assert {item["kind"] for item in response.json()["resources"]} == {
        "resource",
        "resource_template",
    }
    assert "tools" not in response.json()


def test_mixed_capability_changes_commit_together_and_stale_description_writes_nothing(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    url = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    activations = [
        activate(kind, key, "enabled")
        for kind, key in (("tool", "echo"), ("prompt", "summarize"), ("resource", "kb://guide"),
                          ("resource_template", "kb://articles/{article_id}"))
    ]
    policy = {
        "operation": "set_capability_invocation_policy", "capability_kind": "tool",
        "capability_key": "echo", "mode": "ask", "expected_revision": 0,
    }
    description = {"operation": "set_capability_description", "description": "Knowledge", "expected_revision": 0}
    saved = client.patch(url, json={"operations": [*activations, policy, description]})
    assert saved.status_code == 200
    body = saved.json()
    assert body == client.get(url).json()
    assert body["description"]["override"] == {"state": "overridden", "description": "Knowledge", "revision": 1}
    echo = next(tool for tool in body["tools"] if tool["name"] == "echo")
    assert (echo["activation_status"], echo["invocation_mode"], echo["policy_revision"]) == ("enabled", "ask", 1)
    assert [prompt["activation_status"] for prompt in body["prompts"]] == ["enabled"]
    assert [resource["activation_status"] for resource in body["resources"]] == ["enabled", "enabled"]
    events = "/system/events?after_sequence=0&limit=100"
    before = client.get(events).json()
    stale = client.patch(url, json={"operations": [
        *[{**activation, "activation_status": "disabled"} for activation in activations],
        {**policy, "mode": "direct", "expected_revision": 1},
        {"operation": "use_system_capability_description", "expected_revision": 0},
    ]})
    assert stale.status_code == 409
    assert stale.json() == {"detail": {"code": "capability_description_revision_conflict", "current": body["description"]}}
    assert client.get(url).json() == body
    assert client.get(events).json() == before


def test_prompt_activation_patch_emits_capability_activation_changed_event(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    response = client.patch(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=prompts",
        json={"operations": [activate("prompt", "summarize", "enabled")]},
    )
    events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()

    assert response.status_code == 200
    assert response.json() == {
        "connector_kind": "downstream_mcp",
        "connector_id": connector_id,
        "prompts": [{
            "name": "summarize", "description": "Summarize an article.", "activation_status": "enabled",
            "arguments": [{"name": "article_id", "description": "Article identifier.", "required": True}],
        }],
    }
    assert len(events) == 1
    assert events[-1]["event"]["metadata"] == {
        "connector_kind": "downstream_mcp",
        "connector_id": connector_id,
        "capability_kind": "prompt",
        "capability_key": "summarize",
    }


def test_resource_activation_patch_emits_capability_activation_changed_events(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    response = client.patch(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=resources",
        json={
            "operations": [
                {
                    "operation": "set_capability_activation", "capability_key": "kb://guide",
                    "capability_kind": "resource",
                    "activation_status": "enabled",
                },
                {
                    "operation": "set_capability_activation", "capability_key": "kb://articles/{article_id}",
                    "capability_kind": "resource_template",
                    "activation_status": "enabled",
                },
            ]
        },
    )
    events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()

    assert response.status_code == 200
    assert {(item["kind"], item["uri"], item["activation_status"]) for item in response.json()["resources"]} == {
        ("resource", "kb://guide", "enabled"),
        ("resource_template", "kb://articles/{article_id}", "enabled"),
    }
    assert len(events) == 2
    assert {event["event"]["metadata"]["capability_kind"] for event in events[-2:]} == {
        "resource",
        "resource_template",
    }
    assert {event["event"]["metadata"]["capability_key"] for event in events[-2:]} == {
        "kb://guide",
        "kb://articles/{article_id}",
    }


def test_capability_description_override_changes_emit_sanitized_durable_events(
    mixed: tuple[TestClient, str],
) -> None:
    client, connector_id = mixed
    set_response = client.patch(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=description",
        json={"operations": [{
            "operation": "set_capability_description",
            "description": "Find deliberately renamed test capabilities",
            "expected_revision": 0,
        }]},
    )

    assert set_response.status_code == 200
    clear_response = client.patch(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=description",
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
        {"connector_kind": "downstream_mcp", "connector_id": connector_id, "action": "set", "revision": "1"},
        {"connector_kind": "downstream_mcp", "connector_id": connector_id, "action": "clear", "revision": "2"},
    ]
    serialized_events = str(events)
    assert "Find deliberately" not in serialized_events
    assert "bearer_token" not in serialized_events
    assert "secret" not in serialized_events
    assert "operation_name" not in serialized_events


def test_invalid_kind_cannot_read_or_mutate_a_real_downstream_target(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    path = f"/api/admin/connectors/unknown/{connector_id}/capabilities"
    assert client.get(f"/api/admin/connectors/inventory/unknown/{connector_id}").status_code == 422
    assert client.get(path).status_code == 422
    patch = {"operations": [activate("tool", "echo", "enabled")]}
    assert client.patch(path, json=patch).status_code == 422
    current = client.get(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities").raise_for_status()
    assert _states(current.json())["echo"] == ("disabled", "direct", 0)


def test_publication_events_identify_only_connector_and_state(mixed: tuple[TestClient, str]) -> None:
    client, connector_id = mixed
    for operation, status in (("publish", "published"), ("unpublish", "unpublished")):
        result = client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/{operation}")
        assert result.raise_for_status().json() == {"connector_id": connector_id, "publication_status": status}
    events = client.get("/system/events?after_sequence=0&limit=100&event_type=connector.publication.changed")
    published, unpublished = events.raise_for_status().json()
    for entry, state in ((published, "published"), (unpublished, "unpublished")):
        assert entry["event"] == {
            "event_type": "connector.publication.changed", "subject": f"connector:{connector_id}",
            "metadata": {"connector_id": connector_id, "state": state}, "occurred_at": entry["event"]["occurred_at"],
        }


@pytest.mark.parametrize("kind", ["catalog", "mcp", "unknown", "SDK"])
def test_publication_rejects_invalid_connector_kinds(mixed: tuple[TestClient, str], kind: str) -> None:
    client, connector_id = mixed
    response = client.post(f"/api/admin/connectors/{kind}/{connector_id}/publish")

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_publication_request"}}


@pytest.mark.parametrize("action", ["publish", "unpublish"])
def test_downstream_publication_rejects_nonempty_bodies_without_changing_status(mixed: tuple[TestClient, str], action: str) -> None:
    client, connector_id = mixed
    if action == "unpublish":
        assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200

    response = client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/{action}", json={})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "publication_body_not_allowed"}}
    connector = client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"][0]
    assert connector["publication_status"] == ("unpublished" if action == "publish" else "published")
