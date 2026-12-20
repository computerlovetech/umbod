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
from tests.support.connector_grant_http import register_group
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


_NATIVE = "/api/admin/connectors/native/test/capabilities"
_DIRECT = {"mode": "direct", "groups": {}}


def _exposure(revision: int, policy: dict[str, object]) -> dict[str, object]:
    return {"operation": "set_tool_exposure", "expected_revision": revision, "policy": policy}


@pytest.fixture
def deferred_deployment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    availability = tmp_path / "availability.json"
    availability.write_text(json.dumps({"connectors": [{"id": "test"}]}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability))
    monkeypatch.setenv("UMBOD_TOOL_EXPOSURE_DEFAULT_MODE", "deferred")


@pytest.mark.usefixtures("deferred_deployment")
def test_upload_provider_rejects_code_mode() -> None:
    registration = {**TestConnectorPlugin.registration(), "requires_direct_tools": True}
    client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=[registration]))
    url = f"{_NATIVE}?include=exposure"
    result = client.patch(url, json={"operations": [_exposure(0, {"mode": "code_mode", "groups": {}})]})
    assert result.status_code == 422
    assert result.json()["detail"]["code"] == "direct_tools_required"
    assert client.get(url).json()["exposure"] == {"revision": 0, "policy": _DIRECT}


@pytest.mark.usefixtures("deferred_deployment")
def test_deployment_mode_is_projected_and_cannot_be_replaced() -> None:
    client = TestClient(create_app(settings=in_memory_app_settings(), connector_registrations=[TestConnectorPlugin.registration()]))
    register_group(client, "team")
    url = f"{_NATIVE}?include=exposure"
    policy = {"mode": "deferred", "groups": {"team": {"mode": "direct"}}}
    assert client.get(url).json()["exposure"]["policy"]["mode"] == "deferred"
    saved = client.patch(url, json={"operations": [_exposure(0, policy)]})
    assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
    rejected = client.patch(url, json={"operations": [_exposure(1, _DIRECT)]})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "deployment_default_required"
    assert client.get(url).json() == saved.json()


def test_native_exposure_is_opt_in_and_defaults_to_direct(native_client: TestClient) -> None:
    initial = {"revision": 0, "policy": _DIRECT}
    assert "exposure" not in native_client.get(_NATIVE).json()
    assert native_client.get(f"{_NATIVE}?include=exposure").json() == {
        "connector_kind": "native", "connector_id": "test", "exposure": initial,
    }


def test_group_exposure_is_idempotent_and_resets_to_direct(native_client: TestClient) -> None:
    assert native_client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    url = f"{_NATIVE}?include=exposure"
    policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
    for revision in (0, 1):
        saved = native_client.patch(url, json={"operations": [_exposure(revision, policy)]})
        assert saved.status_code == 200
        assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
        assert native_client.get(url).json() == saved.json()

    reset = native_client.patch(url, json={"operations": [_exposure(1, _DIRECT)]})
    assert reset.json()["exposure"] == {"revision": 2, "policy": _DIRECT}
    assert native_client.get(url).json() == reset.json()


def test_stale_exposure_prevents_description_change(native_client: TestClient) -> None:
    url = f"{_NATIVE}?include=description&include=exposure"
    before = native_client.get(url).json()
    response = native_client.patch(_NATIVE, json={"operations": [
        {"operation": "set_capability_description", "expected_revision": 0, "description": "Revised"},
        _exposure(1, _DIRECT),
    ]})
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "tool_exposure_revision_conflict", "current": before["exposure"]}
    assert native_client.get(url).json() == before


def test_stale_description_prevents_exposure_change(native_client: TestClient) -> None:
    register_group(native_client, "team")
    response = native_client.patch(_NATIVE, json={"operations": [
        _exposure(0, {"mode": "direct", "groups": {"team": {"mode": "deferred"}}}),
        {"operation": "set_capability_description", "expected_revision": 1, "description": "Revised"},
    ]})
    assert response.status_code == 409
    assert native_client.get(f"{_NATIVE}?include=exposure").json()["exposure"] == {"revision": 0, "policy": _DIRECT}


@pytest.mark.parametrize("operations", [
    [_exposure(0, _DIRECT), _exposure(0, _DIRECT)],
    [_exposure(0, {"mode": "direct", "groups": {"missing": {"mode": "code_mode"}}})],
    [_exposure(-1, _DIRECT)],
    [_exposure(0, {"mode": "invalid", "groups": {}})],
    [_exposure(0, {"discovery": "direct", "code_mode": False, "groups": {}})],
])
def test_invalid_exposure_leaves_state_unchanged(native_client: TestClient, operations: list[dict[str, object]]) -> None:
    response = native_client.patch(_NATIVE, json={"operations": operations})
    assert response.status_code == 422
    assert native_client.get(f"{_NATIVE}?include=exposure").json()["exposure"] == {"revision": 0, "policy": _DIRECT}


def test_duplicate_exposure_group_keys_are_rejected(native_client: TestClient) -> None:
    assert native_client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    response = native_client.patch(
        _NATIVE, headers={"Content-Type": "application/json"},
        content='{"operations":[{"operation":"set_tool_exposure","expected_revision":0,'
                '"policy":{"mode":"direct","groups":{"team":{"mode":"direct"},"team":{"mode":"code_mode"}}}}]}',
    )
    assert response.status_code == 422


@pytest.mark.parametrize("kind", ["native", "downstream_mcp"])
def test_exposure_requires_existing_target(native_client: TestClient, kind: str) -> None:
    url = f"/api/admin/connectors/{kind}/missing/capabilities?include=exposure"
    assert native_client.get(url).status_code == 404
    assert native_client.patch(url, json={"operations": [_exposure(0, _DIRECT)]}).status_code == 404


def test_downstream_exposure_does_not_require_tool_inventory(downstream_client: tuple[TestClient, str]) -> None:
    client, connector_id = downstream_client
    url = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=exposure"
    register_group(client, "team")
    policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
    saved = client.patch(url, json={"operations": [_exposure(0, policy)]})
    assert saved.status_code == 200
    assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
    assert client.get(url).json() == saved.json()
