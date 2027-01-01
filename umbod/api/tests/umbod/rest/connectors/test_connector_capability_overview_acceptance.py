from collections.abc import Iterator
from typing import Literal

import pytest
from fastapi.testclient import TestClient

from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.umbod.rest.connectors.downstream_mcp.connector_http import connector_payload, echo_catalog, install_probe
from umbod.core.connectors.downstream_mcp.probe import ProbeCapabilities, ScriptedDownstreamMcpProbe
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


@pytest.fixture
def downstream(request: pytest.FixtureRequest) -> Iterator[tuple[TestClient, str]]:
    settings = APISettings(
        runtime={"profile": "local", "auth": "simulation"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        mcp={"tool_exposure_default_mode": getattr(request, "param", "direct")},
    )
    app = create_app(settings)
    install_probe(app, ScriptedDownstreamMcpProbe((
        ProbeCapabilities(capabilities=echo_catalog(), endpoint_url="https://example.test/mcp"),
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


@pytest.fixture
def assignable(downstream: tuple[TestClient, str]) -> tuple[TestClient, str]:
    client, connector_id = downstream
    client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").raise_for_status()
    register_group(client, "team")
    return downstream


def _set_team_exposure(client: TestClient, connector_id: str, revision: int, mode: str) -> None:
    patch_connector_grants(client, "team", {
        "exposures": [{"connector_id": connector_id, "expected_revision": revision, "mode": mode}],
    })


@pytest.mark.parametrize("downstream", ["deferred"], indirect=True)
def test_deployment_mode_is_projected_and_cannot_be_replaced(assignable: tuple[TestClient, str]) -> None:
    client, connector_id = assignable
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"

    url = f"{capabilities}?include=exposure"
    policy = {"mode": "deferred", "groups": {"team": {"mode": "direct"}}}
    assert client.get(url).json()["exposure"]["policy"]["mode"] == "deferred"
    _set_team_exposure(client, connector_id, 0, "direct")
    saved = client.get(url).json()
    assert saved["exposure"] == {"revision": 1, "policy": policy}
    rejected = client.patch(url, json={"operations": [{
        "operation": "set_tool_exposure", "expected_revision": 1, "policy": _DIRECT,
    }]})
    assert rejected.status_code == 422
    assert rejected.json() == {"detail": {"code": "invalid_capability_request"}}
    assert client.get(url).json() == saved


def test_exposure_is_opt_in_and_defaults_to_direct(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    initial = {"revision": 0, "policy": _DIRECT}
    assert "exposure" not in client.get(capabilities).json()
    assert client.get(f"{capabilities}?include=exposure").json() == {
        "connector_kind": "downstream_mcp", "connector_id": connector_id, "exposure": initial,
    }


def test_group_exposure_is_idempotent_and_resets_to_direct(assignable: tuple[TestClient, str]) -> None:
    client, connector_id = assignable
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"

    url = f"{capabilities}?include=exposure"
    policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
    for revision in (0, 1):
        _set_team_exposure(client, connector_id, revision, "code_mode")
        assert client.get(url).json()["exposure"] == {"revision": 1, "policy": policy}

    _set_team_exposure(client, connector_id, 1, "inherit")
    assert client.get(url).json()["exposure"] == {"revision": 2, "policy": _DIRECT}


_DESCRIPTION = {"operation": "set_capability_description", "expected_revision": 0, "description": "Revised"}
_RETIRED = {"operation": "set_tool_exposure", "expected_revision": 1, "policy": _DIRECT}


@pytest.mark.parametrize("body", [
    pytest.param({"operations": [_RETIRED]}, id="exposure-alone"),
    pytest.param({"operations": [_RETIRED, _DESCRIPTION]}, id="exposure-first"),
    pytest.param({"operations": [_DESCRIPTION, _RETIRED]}, id="exposure-last"),
    pytest.param({"operations": [{**_RETIRED, "expected_revision": 0}]}, id="stale-without-policy-disclosure"),
    pytest.param({"operations": []}, id="empty"),
    pytest.param({"operations": [_DESCRIPTION], "policy": "private-input"}, id="extra-field"),
    pytest.param({"operations": [{**_DESCRIPTION, "policy": "private-input"}]}, id="extra-operation-field"),
])
def test_invalid_capability_batch_cannot_change_or_disclose_policy(
    assignable: tuple[TestClient, str], body: dict[str, object],
) -> None:
    client, connector_id = assignable
    _set_team_exposure(client, connector_id, 0, "deferred")
    url = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=description&include=exposure"
    before = client.get(url).raise_for_status().json()
    assert before["exposure"]["policy"]["groups"] == {"team": {"mode": "deferred"}}

    rejected = client.patch(url, json=body)
    assert rejected.status_code == 422
    assert rejected.json() == {"detail": {"code": "invalid_capability_request"}}
    assert client.get(url).json() == before

    saved = client.patch(url, json={"operations": [_DESCRIPTION]}).raise_for_status().json()
    assert saved["description"]["effective_description"] == "Revised"
    assert saved["exposure"] == before["exposure"]


def test_duplicate_operations_key_cannot_hide_exposure(downstream: tuple[TestClient, str]) -> None:
    client, connector_id = downstream
    capabilities = f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities"
    response = client.patch(
        capabilities, headers={"Content-Type": "application/json"},
        content='{"operations":[{"operation":"set_tool_exposure","expected_revision":0,'
                '"policy":{"mode":"direct","groups":{}}}],"operations":['
                '{"operation":"set_capability_description","description":"Revised","expected_revision":0}]}',
    )
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_capability_request"}}


def test_capability_openapi_excludes_exposure_writes_and_conflicts(downstream: tuple[TestClient, str]) -> None:
    client, _ = downstream
    document = client.get("/api/admin/openapi.json").raise_for_status().json()
    patch = document["paths"]["/connectors/{connector_kind}/{connector_id}/capabilities"]["patch"]
    schemas = document["components"]["schemas"]
    reference = patch["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    request = schemas[reference.split("/")[-1]]
    assert request["additionalProperties"] is False
    operations = request["properties"]["operations"]
    assert operations["minItems"] == 1
    assert set(operations["items"]["discriminator"]["mapping"]) == {
        "set_capability_activation", "set_capability_invocation_policy",
        "set_capability_description", "use_system_capability_description",
    }
    assert "409" in patch["responses"]
    assert "ExposureConflict" not in schemas


@pytest.mark.parametrize("kind", ["sdk", "downstream_mcp"])
def test_exposure_requires_existing_target(downstream: tuple[TestClient, str], kind: str) -> None:
    client, _ = downstream
    url = f"/api/admin/connectors/{kind}/missing/capabilities?include=exposure"
    assert client.get(url).status_code == 404
    assert client.patch(url, json={"operations": [_DESCRIPTION]}).status_code == 404
