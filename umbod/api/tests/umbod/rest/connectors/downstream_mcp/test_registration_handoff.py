from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    ProbeCapabilities,
    ScriptedDownstreamMcpProbe,
)
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup,
    DownstreamSetupService,
    PendingDownstreamSetup,
    PrepareDownstreamSetup,
    RegisteredDownstreamSetup,
)
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_connector_probe
from umbod.rest.connectors.downstream_mcp.setup_routes import get_downstream_setup_service
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_ORIGIN = "http://127.0.0.1:24911"
_PATH = "/api/admin/connectors/mcp"
_ENDPOINT = "https://corrected.example.com/mcp"


@dataclass(frozen=True)
class Workspace:
    client: TestClient
    admin: FastAPI
    service: DownstreamSetupService
    pending: PendingDownstreamSetup
    probe: ScriptedDownstreamMcpProbe


@pytest.fixture(params=[True, False], ids=["packaged", "development"])
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> APISettings:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return APISettings(
        rest={"metrics_enabled": False},
        runtime={"profile": "local", "auth": "dev"},
        mcp={"packaged_local_mode": request.param},
        endpoints={"site_base_url": _ORIGIN},
        admin_authentication={
            "mode": "simulation", "environment": "development", "simulated_admin": True,
            "simulated_user_id": "workspace-administrator",
        },
        personal_connections={"enabled": True, "identity_namespace": "test:catalogue"},
    )


@pytest.fixture
def workspace(settings: APISettings) -> Iterator[Workspace]:
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    app = create_app_with_dependency_factories(factories)
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    probe = ScriptedDownstreamMcpProbe([
        ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=_ENDPOINT),
    ])

    def get_probe() -> ScriptedDownstreamMcpProbe:
        return probe

    admin.dependency_overrides[get_downstream_connector_probe] = get_probe
    service = DownstreamSetupService(runtime.database, clock=utc_now)
    with TestClient(app, base_url=_ORIGIN, headers={"Origin": _ORIGIN, "X-Umbod-Web-Request": "1"}) as client:
        pending = client.portal.call(
            service.prepare, PrepareDownstreamSetup(
                "https://suggested.example.com/mcp", "Proposed", uuid4(),
                "Search listings", "listings", "/mcp/proxies/listings",
            ),
        )
        assert isinstance(pending, PendingDownstreamSetup)
        client.headers["X-Umbod-Setup-Id"] = str(pending.setup_id)
        yield Workspace(client, admin, service, pending, probe)


def _payload(mode: str) -> dict[str, dict[str, str]]:
    configuration = {"endpoint_url": _ENDPOINT}
    if mode == "shared":
        configuration["auth_mode"] = "none"
    return {
        "metadata": {
            "display_name": "Reviewed", "capability_description": "Manage listings",
            "public_path": "/mcp/proxies/reviewed",
        },
        "configuration": configuration,
    }


@pytest.mark.parametrize(("path", "mode"), [(_PATH, "shared"), (_PATH + "/personal-oauth", "personal")])
def test_registration_associates_corrected_endpoint_without_publishing(
    workspace: Workspace, path: str, mode: str,
) -> None:
    client = workspace.client
    review = client.get(f"{_PATH}/setup/{workspace.pending.setup_id}")
    assert review.status_code == 200
    assert review.json()["endpoint_url"] == "https://suggested.example.com/mcp"
    created = client.post(path, json=_payload(mode))
    assert created.status_code == 201
    body = created.json()
    assert body["endpoint_url"] == _ENDPOINT
    assert body["publication_status"] == "unpublished"
    receipt = client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id)
    assert isinstance(receipt, RegisteredDownstreamSetup)
    assert receipt.connector_id == body["connector_id"]
    assert receipt.authorization_mode == mode
    replay = client.post(path, json=_payload(mode))
    assert replay.status_code == 409
    assert replay.json() == {"detail": {"code": "downstream_setup_conflict"}}
    assert len(workspace.probe.commands) == (1 if mode == "shared" else 0)


def test_handoff_rejects_separate_override_write_before_discovery(workspace: Workspace) -> None:
    body = _payload("shared")
    body["capability_description_override"] = {"state": "overridden", "description": "Separate override"}
    response = workspace.client.post(_PATH, json=body)
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "setup_override_not_supported"}}
    assert not workspace.probe.commands
    assert workspace.client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id) == workspace.pending


def test_delete_closes_registered_setup(workspace: Workspace) -> None:
    client = workspace.client
    created = client.post(_PATH, json=_payload("shared")).json()
    assert client.delete(f"{_PATH}/{created['connector_id']}").status_code == 204
    receipt = client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id)
    assert isinstance(receipt, ClosedDownstreamSetup)
    assert receipt.reason == "deleted"


@pytest.mark.parametrize(("path", "mode"), [(_PATH, "shared"), (_PATH + "/personal-oauth", "personal")])
def test_cancel_after_preflight_rolls_back_registration(workspace: Workspace, path: str, mode: str) -> None:
    class CancelDuringPreflight:
        async def status_by_id(self, setup_id: UUID) -> PendingDownstreamSetup:
            await workspace.service.cancel(setup_id)
            return workspace.pending

    workspace.admin.dependency_overrides[get_downstream_setup_service] = CancelDuringPreflight
    response = workspace.client.post(path, json=_payload(mode))
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "downstream_setup_conflict"}}
    assert workspace.client.get(_PATH).json() == {"connectors": []}


def test_invalid_setup_id_is_not_echoed_or_treated_as_standalone(workspace: Workspace) -> None:
    workspace.client.headers["X-Umbod-Setup-Id"] = "invalid-sensitive-value"
    response = workspace.client.post(_PATH, json=_payload("shared"))
    assert response.status_code == 404
    assert "invalid-sensitive-value" not in response.text
    assert not workspace.probe.commands


def test_standalone_registration_leaves_pending_handoff_unchanged(workspace: Workspace) -> None:
    del workspace.client.headers["X-Umbod-Setup-Id"]
    assert workspace.client.post(_PATH, json=_payload("shared")).status_code == 201
    assert workspace.client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id) == workspace.pending


def test_missing_origin_denies_handoff_before_probe(workspace: Workspace) -> None:
    del workspace.client.headers["Origin"]
    response = workspace.client.post(_PATH, json=_payload("shared"))
    assert response.status_code == 404
    assert not workspace.probe.commands
