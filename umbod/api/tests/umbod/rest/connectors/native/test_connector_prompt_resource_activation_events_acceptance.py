import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.capability_operations import activate
from tests.support.configuration import in_memory_app_settings
from umbod.rest.main import create_app

from tests.support.connector_plugins import TestConnectorPlugin

@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    availability_path = tmp_path / "connector-availability.json"
    availability_path.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
    registration = TestConnectorPlugin.registration()
    registration["prompt_descriptions"] = [
        {
            "name": "summarize",
            "description": "Summarize an article.",
            "arguments": [
                {"name": "article_id", "description": "Article identifier.", "required": True}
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
    return TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=[registration]))


def test_mixed_capability_changes_commit_together_and_stale_description_writes_nothing(client: TestClient) -> None:
    url = "/api/admin/connectors/native/test/capabilities"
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


def test_prompt_activation_patch_emits_capability_activation_changed_event(client: TestClient) -> None:
    response = client.patch(
        "/api/admin/connectors/native/test/capabilities?include=prompts",
        json={"operations": [activate("prompt", "summarize", "enabled")]},
    )
    events = client.get(
        "/system/events?after_sequence=0&limit=100&event_type=connector.capability_activation.changed"
    ).json()

    assert response.status_code == 200
    assert response.json() == {
        "connector_kind": "native",
        "connector_id": "test",
        "prompts": [{
            "name": "summarize", "description": "Summarize an article.", "activation_status": "enabled",
            "arguments": [{"name": "article_id", "description": "Article identifier.", "required": True}],
        }],
    }
    assert len(events) == 1
    assert events[-1]["event"]["metadata"] == {
        "connector_kind": "native",
        "connector_id": "test",
        "capability_kind": "prompt",
        "capability_key": "summarize",
    }


def test_resource_activation_patch_emits_capability_activation_changed_events(
    client: TestClient,
) -> None:
    response = client.patch(
        "/api/admin/connectors/native/test/capabilities?include=resources",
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
