from collections.abc import Iterator
from dataclasses import dataclass, replace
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
from umbod.core.connectors.downstream_mcp.setup.authentication import NoAuthentication, StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.setup import SetupFailure
from umbod.core.connectors import native_setup_schema as native
from umbod.core.persistence import Database, InsertCommand, TransactionMode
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
    database: Database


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
        yield Workspace(client, admin, service, pending, probe, runtime.database)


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
    review = client.get(f"/api/admin/connector-proposals/{workspace.pending.setup_id}")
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


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel")])
def test_downstream_setup_routes_are_retired(workspace: Workspace, method: str, suffix: str) -> None:
    response = workspace.client.request(method, f"{_PATH}/setup/{workspace.pending.setup_id}{suffix}")

    assert response.status_code == 404


def test_ambiguous_proposal_cannot_be_reviewed_or_changed(workspace: Workspace) -> None:
    identifier = workspace.pending.setup_id

    async def insert_native_proposal() -> None:
        expires = int(workspace.pending.expires_at.timestamp())
        row = native.SetupRow(
            setup_id=str(identifier), idempotency_key=str(uuid4()), purge_at=expires,
            record=native.SetupRecord(
                connector_id="native", revision="1", fingerprint="native", expires_at=expires,
                state=native.Pending(kind="pending", settings={}),
            ),
        )
        async with workspace.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(native.SETUPS, InsertCommand(row=row))

    workspace.client.portal.call(insert_native_proposal)
    path = f"/api/admin/connector-proposals/{identifier}"
    for method, suffix in (("GET", ""), ("POST", "/approve"), ("POST", "/cancel")):
        response = workspace.client.request(method, path + suffix)
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"
    assert workspace.client.portal.call(workspace.service.status_by_id, identifier) == workspace.pending


def test_cancel_targets_the_proposal_uuid_not_the_registration_header(workspace: Workspace) -> None:
    client = workspace.client
    other = client.portal.call(
        workspace.service.prepare, PrepareDownstreamSetup(
            "https://other.example.com/mcp", "Other", uuid4(), "Other tools", "other", "/mcp/proxies/other",
        ),
    )
    assert isinstance(other, PendingDownstreamSetup)
    path = f"/api/admin/connector-proposals/{other.setup_id}"

    response = client.post(f"{path}/cancel")

    assert response.status_code == 200
    assert response.json() == {"status": "needs_attention", "reason": "cancelled"}
    assert client.get(path).json() == response.json()
    assert client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id) == workspace.pending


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
    assert workspace.client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json() == {"downstream_mcp": {"status": "available", "connectors": []}}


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


def _snapshot(workspace: Workspace, connector_id: str) -> DownstreamSnapshot:
    snapshot = workspace.client.portal.call(inspect_downstream_setup, workspace.database, connector_id)
    assert isinstance(snapshot, DownstreamSnapshot)
    return snapshot


def _prepare_update(workspace: Workspace, command: PrepareDownstreamSetup) -> tuple[str, dict[str, object]]:
    pending = workspace.client.portal.call(workspace.service.prepare, command)
    assert isinstance(pending, PendingDownstreamSetup)
    assert pending.endpoint_url == "" and pending.public_path == ""
    path = f"/api/admin/connector-proposals/{pending.setup_id}"
    response = workspace.client.get(path)
    assert response.status_code == 200 and "browser-secret" not in response.text
    review = response.json()
    assert review["operation"] == "configure" and review["connector_id"] == command.connector_id
    assert review["endpoint_url"] == _ENDPOINT
    approval = {key: review[key] for key in (
        "endpoint_url", "display_name", "public_path", "tool_name_prefix", "capability_description",
        "authentication", "credential_action",
    )}
    return path, {**approval, "bearer_token": ""}


def _existing(workspace: Workspace) -> PrepareDownstreamSetup:
    payload = _payload("shared")
    payload["configuration"].update(auth_mode="static_bearer", bearer_token="browser-secret")
    created = workspace.client.post(_PATH, json=payload)
    assert created.status_code == 201
    connector_id = created.json()["connector_id"]
    del workspace.client.headers["X-Umbod-Setup-Id"]
    snapshot = _snapshot(workspace, connector_id)
    assert snapshot.credential_configured
    return PrepareDownstreamSetup(
        "", "Proposed", uuid4(), "", "", "", connector_id=connector_id, expected_revision=snapshot.revision,
    )


def test_review_preserves_credentials_and_rejects_stale_or_redirected_approvals(workspace: Workspace) -> None:
    command = _existing(workspace)
    client = workspace.client
    path, body = _prepare_update(workspace, command)
    stale, _ = _prepare_update(workspace, replace(command, idempotency_key=uuid4()))
    assert body["display_name"] == "Proposed" and body["public_path"] == "/mcp/proxies/reviewed"
    client.headers["X-Umbod-Setup-Id"] = path.rsplit("/", 1)[1]
    assert client.post(_PATH, json=_payload("shared")).status_code == 409
    del client.headers["X-Umbod-Setup-Id"]
    approve = path + "/approve"
    redirected = {**body, "endpoint_url": "https://different.example/mcp"}
    assert client.post(approve, json=redirected).status_code == 422
    invalid = client.post(approve, json={**body, "bearer_token": "browser-secret"})
    assert invalid.status_code == 422 and "browser-secret" not in invalid.text
    assert client.post(approve, json=body, headers={"Origin": "https://other.example"}).status_code == 404
    result = client.post(approve, json={**body, "display_name": "Corrected"})
    assert result.json() == {"status": "registered", "connector_id": command.connector_id, "authorization_mode": "shared"}
    assert client.get(path).json() == result.json()
    assert client.post(approve, json=body).status_code == 409
    assert client.post(stale + "/approve", json=body).status_code == 409
    assert client.get(stale).json()["reason"] == "configuration_changed"
    assert client.portal.call(workspace.service.prepare, replace(command, idempotency_key=uuid4())) == SetupFailure("ineligible")
    assert isinstance(client.portal.call(workspace.service.prepare, command), RegisteredDownstreamSetup)
    snapshot = _snapshot(workspace, command.connector_id)
    assert snapshot.definition.display_name == "Corrected" and snapshot.credential_configured
    assert len(workspace.probe.commands) == 1


def test_replacement_and_removal_require_explicit_intent(workspace: Workspace) -> None:
    command = _existing(workspace)
    client = workspace.client
    auth = StaticAuthentication(auth_type="static_bearer", header_type="custom", custom_header_name="X-Key")
    for invalid in (replace(command, authentication=auth), replace(command, endpoint_url="https://different.example/mcp")):
        assert client.portal.call(workspace.service.prepare, invalid) == SetupFailure("ineligible")
    path, body = _prepare_update(workspace, replace(command, authentication=auth, credential_action="replace"))
    assert client.post(path + "/approve", json=body).status_code == 422
    assert len(workspace.probe.commands) == 1
    result = client.post(path + "/approve", json={**body, "bearer_token": "fresh-browser-secret"})
    assert result.status_code == 200 and "browser-secret" not in result.text
    snapshot = _snapshot(workspace, command.connector_id)
    assert snapshot.definition.custom_header_name == "X-Key" and snapshot.credential_configured
    remove = replace(
        command, authentication=NoAuthentication(auth_type="none"), credential_action="remove",
        expected_revision=snapshot.revision, idempotency_key=uuid4(),
    )
    path, body = _prepare_update(workspace, remove)
    assert client.post(path + "/approve", json=body).status_code == 200
    snapshot = _snapshot(workspace, command.connector_id)
    assert snapshot.definition.auth_type == "none" and not snapshot.credential_configured
    assert len(workspace.probe.commands) == 1


def test_missing_origin_denies_handoff_before_probe(workspace: Workspace) -> None:
    del workspace.client.headers["Origin"]
    response = workspace.client.post(_PATH, json=_payload("shared"))
    assert response.status_code == 404
    assert not workspace.probe.commands
