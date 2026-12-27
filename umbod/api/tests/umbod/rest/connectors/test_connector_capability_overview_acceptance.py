from collections.abc import Iterator
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from tests.support.connector_grant_http import register_group
from tests.umbod.rest.connectors.downstream_mcp.connector_http import connector_payload, install_probe
from umbod.core.connectors.downstream_mcp.probe import DiscoveredCapabilities, ProbeCapabilities, ScriptedDownstreamMcpProbe
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


@pytest.fixture
def downstream(request: pytest.FixtureRequest) -> Iterator[tuple[TestClient, str]]:
    settings = APISettings(
        runtime={"profile": "local", "auth": "dev"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        mcp={"tool_exposure_default_mode": getattr(request, "param", "direct")},
    )
    app = create_app(settings)
    install_probe(app, ScriptedDownstreamMcpProbe((
        ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url="https://example.test/mcp"),
    )))
    with TestClient(app) as client:
        created = client.post("/api/admin/connectors/mcp", json=connector_payload()).raise_for_status().json()
        yield client, created["connector_id"]


@pytest.mark.parametrize("capability_kind", ["prompts", "resources"])
def test_new_proxied_connector_has_empty_read_only_capability_catalogs(
    downstream: tuple[TestClient, str], capability_kind: Literal["prompts", "resources"]
) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"

    response = client.get(f"{capabilities}?include={capability_kind}")

    assert response.status_code == 200
    assert response.json()[capability_kind] == []
    assert set(response.json()) == {"connector_id", "connector_kind", capability_kind}
    assert "tools" not in response.json()


_DIRECT = {"mode": "direct", "groups": {}}


def _exposure(revision: int, policy: dict[str, object]) -> dict[str, object]:
    return {"operation": "set_tool_exposure", "expected_revision": revision, "policy": policy}


@pytest.mark.parametrize("downstream", ["deferred"], indirect=True)
def test_deployment_mode_is_projected_and_cannot_be_replaced(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    register_group(client, "team")
    url = f"{capabilities}?include=exposure"
    policy = {"mode": "deferred", "groups": {"team": {"mode": "direct"}}}
    assert client.get(url).json()["exposure"]["policy"]["mode"] == "deferred"
    saved = client.patch(url, json={"operations": [_exposure(0, policy)]})
    assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
    rejected = client.patch(url, json={"operations": [_exposure(1, _DIRECT)]})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "deployment_default_required"
    assert client.get(url).json() == saved.json()


def test_exposure_is_opt_in_and_defaults_to_direct(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    initial = {"revision": 0, "policy": _DIRECT}
    assert "exposure" not in client.get(capabilities).json()
    assert client.get(f"{capabilities}?include=exposure").json() == {
        "connector_kind": "downstream_mcp", "connector_id": connector_id, "exposure": initial,
    }


def test_group_exposure_is_idempotent_and_resets_to_direct(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    url = f"{capabilities}?include=exposure"
    policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
    for revision in (0, 1):
        saved = client.patch(url, json={"operations": [_exposure(revision, policy)]})
        assert saved.status_code == 200
        assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
        assert client.get(url).json() == saved.json()

    reset = client.patch(url, json={"operations": [_exposure(1, _DIRECT)]})
    assert reset.json()["exposure"] == {"revision": 2, "policy": _DIRECT}
    assert client.get(url).json() == reset.json()


def test_stale_exposure_prevents_description_change(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    url = f"{capabilities}?include=description&include=exposure"
    before = client.get(url).json()
    response = client.patch(capabilities, json={"operations": [
        {"operation": "set_capability_description", "expected_revision": 0, "description": "Revised"},
        _exposure(1, _DIRECT),
    ]})
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "tool_exposure_revision_conflict", "current": before["exposure"]}
    assert client.get(url).json() == before


def test_stale_description_prevents_exposure_change(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    register_group(client, "team")
    response = client.patch(capabilities, json={"operations": [
        _exposure(0, {"mode": "direct", "groups": {"team": {"mode": "deferred"}}}),
        {"operation": "set_capability_description", "expected_revision": 1, "description": "Revised"},
    ]})
    assert response.status_code == 409
    assert client.get(f"{capabilities}?include=exposure").json()["exposure"] == {"revision": 0, "policy": _DIRECT}


@pytest.mark.parametrize("operations", [
    [_exposure(0, _DIRECT), _exposure(0, _DIRECT)],
    [_exposure(0, {"mode": "direct", "groups": {"missing": {"mode": "code_mode"}}})],
    [_exposure(-1, _DIRECT)],
    [_exposure(0, {"mode": "invalid", "groups": {}})],
    [_exposure(0, {"discovery": "direct", "code_mode": False, "groups": {}})],
])
def test_invalid_exposure_leaves_state_unchanged(downstream: tuple[TestClient, str], operations: list[dict[str, object]]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    response = client.patch(capabilities, json={"operations": operations})
    assert response.status_code == 422
    assert client.get(f"{capabilities}?include=exposure").json()["exposure"] == {"revision": 0, "policy": _DIRECT}


def test_duplicate_exposure_group_keys_are_rejected(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    response = client.patch(
        capabilities, headers={"Content-Type": "application/json"},
        content='{"operations":[{"operation":"set_tool_exposure","expected_revision":0,'
                '"policy":{"mode":"direct","groups":{"team":{"mode":"direct"},"team":{"mode":"code_mode"}}}}]}',
    )
    assert response.status_code == 422


@pytest.mark.parametrize("kind", ["sdk", "downstream_mcp"])
def test_exposure_requires_existing_target(downstream: tuple[TestClient, str], kind: str) -> None:
    client, _ = downstream
    url = f"/api/admin/connectors/{kind}/missing/capabilities?include=exposure"
    assert client.get(url).status_code == 404
    assert client.patch(url, json={"operations": [_exposure(0, _DIRECT)]}).status_code == 404


def test_downstream_exposure_does_not_require_tool_inventory(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    url = f"{capabilities}?include=exposure"
    register_group(client, "team")
    policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
    saved = client.patch(url, json={"operations": [_exposure(0, policy)]})
    assert saved.status_code == 200
    assert saved.json()["exposure"] == {"revision": 1, "policy": policy}
    assert client.get(url).json() == saved.json()
