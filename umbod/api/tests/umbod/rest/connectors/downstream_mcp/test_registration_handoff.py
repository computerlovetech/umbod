from collections.abc import Iterator
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.umbod.rest.connectors.deletion_review_http import DeletionReviewHttp
from tests.support.personal_oauth_setup import enable_api_setup
from umbod.core.connectors.downstream_mcp.connection import DownstreamMcpConnectionConfiguration
from umbod.core.connectors.downstream_mcp.discovery_evidence import DiscoveryFailureEvidence, DiscoveryHttpResponseEvidence
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    DiscoveredCapabilityTool,
    ProbeCapabilities,
    ProbeFailed,
    ScriptedDownstreamMcpProbe,
)
from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup,
    DownstreamSetupService,
    PendingDownstreamSetup,
    PrepareDownstreamSetup,
    RegisteredDownstreamSetup,
    ReprepareDownstreamSetup,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import NoAuthentication, StaticAuthentication
from umbod.core.connectors.downstream_mcp.setup_identity import SetupActor
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.setup import SetupFailure
from umbod.core.connectors.sdk.setup import schema as sdk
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
def settings(request: pytest.FixtureRequest) -> APISettings:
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
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    app = create_app_with_dependency_factories(factories)
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    success = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=_ENDPOINT)
    probe = ScriptedDownstreamMcpProbe([success, success, success])

    def get_probe() -> ScriptedDownstreamMcpProbe:
        return probe

    enable_api_setup(admin)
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
    if mode == "personal":
        assert body["outcome"] == "ready"
        body = body["connector"]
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


@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", "/approve"), ("POST", "/cancel"), ("POST", "/reprepare")])
def test_unknown_proposal_is_hidden_before_body_validation(workspace: Workspace, method: str, suffix: str) -> None:
    response = workspace.client.request(
        method, f"/api/admin/connector-proposals/{uuid4()}{suffix}",
        content="private-input" if method == "POST" else None, headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "connector_setup_not_found"}}
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_ambiguous_proposal_cannot_be_reviewed_or_changed(workspace: Workspace) -> None:
    identifier = workspace.pending.setup_id

    async def insert_sdk_proposal() -> None:
        expires = int(workspace.pending.expires_at.timestamp())
        row = sdk.SetupRow(
            setup_id=str(identifier), idempotency_key=str(uuid4()), purge_at=expires,
            record=sdk.SetupRecord(
                connector_id=uuid4(), revision_id=uuid4(), fingerprint="sdk", expires_at=expires,
                state=sdk.Pending(kind="pending", targets=(), expected_revision="a" * 64, edit_settings=True, configuration={}),
            ),
        )
        async with workspace.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(sdk.SETUPS, InsertCommand(row=row))

    workspace.client.portal.call(insert_sdk_proposal)
    path = f"/api/admin/connector-proposals/{identifier}"
    for method, suffix in (("GET", ""), ("POST", "/approve"), ("POST", "/reprepare"), ("POST", "/cancel")):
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
    DeletionReviewHttp(client, "downstream_mcp", created["connector_id"], {}).complete()
    receipt = client.portal.call(workspace.service.status_by_id, workspace.pending.setup_id)
    assert isinstance(receipt, ClosedDownstreamSetup)
    assert receipt.reason == "deleted"


@pytest.mark.parametrize(("path", "mode"), [(_PATH, "shared"), (_PATH + "/personal-oauth", "personal")])
def test_cancel_after_preflight_rolls_back_registration(workspace: Workspace, path: str, mode: str) -> None:
    class CancelDuringPreflight:
        async def browser_review(self, setup_id: UUID, *, actor: SetupActor | None) -> PendingDownstreamSetup:
            await workspace.service.cancel(setup_id)
            return workspace.pending

    workspace.admin.dependency_overrides[get_downstream_setup_service] = CancelDuringPreflight
    response = workspace.client.post(path, json=_payload(mode))
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "downstream_setup_conflict"}}
    assert workspace.client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json() == {"items": [{"kind": "downstream_mcp", "status": "available", "connectors": []}]}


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
    assert client.post(approve, json=body).json() == result.json()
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
    assert client.post(path + "/approve", json={**body, "bearer_token": "browser-secret"}).status_code == 422
    assert client.post(path + "/approve", json=body).status_code == 200
    snapshot = _snapshot(workspace, command.connector_id)
    assert snapshot.definition.auth_type == "none" and not snapshot.credential_configured
    assert len(workspace.probe.commands) == 3
    assert workspace.probe.commands[1].custom_header_name == "X-Key"
    assert workspace.probe.commands[2].connection_type == "none"


@pytest.mark.parametrize("reason", ["auth_rejected", "invalid_mcp_protocol", "timeout"])
def test_failed_discovery_preserves_review_and_retry_commits_once(workspace: Workspace, reason: str) -> None:
    command = _existing(workspace)
    auth = StaticAuthentication(auth_type="static_bearer", header_type="bearer")
    path, body = _prepare_update(workspace, replace(command, authentication=auth, credential_action="replace"))
    before = _snapshot(workspace, command.connector_id)
    probe = ScriptedDownstreamMcpProbe([
        ProbeFailed(code=reason),
        ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=_ENDPOINT),
    ])
    workspace.admin.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    approve = path + "/approve"
    failed = workspace.client.post(approve, json={**body, "bearer_token": "failed-browser-secret"})
    assert failed.status_code == 422 and "browser-secret" not in failed.text
    assert failed.json()["detail"]["code"] == reason
    assert failed.json()["detail"]["retryable"] == (reason == "timeout")
    assert _snapshot(workspace, command.connector_id) == before
    assert workspace.client.get(path).json()["status"] == "waiting_for_user"
    corrected = {**body, "bearer_token": "corrected-browser-secret"}
    receipt = workspace.client.post(approve, json=corrected)
    assert receipt.status_code == 200 and "browser-secret" not in receipt.text
    assert workspace.client.post(approve, json=corrected).json() == receipt.json()
    assert _snapshot(workspace, command.connector_id).revision != before.revision
    assert [item.bearer_token.get_secret_value() for item in probe.commands] == [
        "failed-browser-secret", "corrected-browser-secret",
    ]


def test_published_replacement_installs_discovered_tools_and_health_and_unpublishes(workspace: Workspace) -> None:
    def discovery(name: str) -> ProbeCapabilities:
        tool = DiscoveredCapabilityTool(name=name, title=name, description=name, input_schema={"type": "object"})
        return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=(tool,)), endpoint_url=_ENDPOINT)

    probe = ScriptedDownstreamMcpProbe([discovery("previous"), discovery("replacement")])
    workspace.admin.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    command = _existing(workspace)
    member = f"/api/admin/connectors/downstream_mcp/{command.connector_id}"
    assert workspace.client.post(member + "/publish").status_code == 200
    auth = StaticAuthentication(auth_type="static_bearer", header_type="bearer")
    path, body = _prepare_update(workspace, replace(command, authentication=auth, credential_action="replace"))
    result = workspace.client.post(path + "/approve", json={**body, "bearer_token": "rotated-secret"})
    assert result.status_code == 200
    connector = workspace.client.get(f"/api/admin/connectors/inventory/downstream_mcp/{command.connector_id}").json()
    assert connector["publication_status"] == "unpublished"
    assert connector["health"]["status"] == "healthy"
    catalog = workspace.client.get(member + "/capabilities?include=tools").json()
    assert [tool["name"] for tool in catalog["tools"]] == ["replacement"]
    assert len(probe.commands) == 2


def test_cancellation_during_discovery_prevents_replacement_and_receipt(workspace: Workspace) -> None:
    command = _existing(workspace)
    auth = StaticAuthentication(auth_type="static_bearer", header_type="bearer")
    path, body = _prepare_update(workspace, replace(command, authentication=auth, credential_action="replace"))
    before = _snapshot(workspace, command.connector_id)

    class CancellingProbe:
        async def probe(self, configuration: DownstreamMcpConnectionConfiguration) -> ProbeCapabilities:
            await workspace.service.cancel(UUID(path.rsplit("/", 1)[1]))
            return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=configuration.endpoint_url)

    workspace.admin.dependency_overrides[get_downstream_connector_probe] = CancellingProbe
    result = workspace.client.post(path + "/approve", json={**body, "bearer_token": "browser-secret"})
    assert result.status_code == 409
    assert workspace.client.get(path).json()["reason"] == "cancelled"
    assert _snapshot(workspace, command.connector_id) == before


def _replacement() -> dict[str, object]:
    return {
        "endpoint_url": "https://new.example.com/mcp",
        "authentication": StaticAuthentication(auth_type="static_bearer", header_type="basic").model_dump(),
        "credential_action": "replace", "review_version": 0,
    }


def test_corrected_update_survives_replay_and_http_503_until_explicit_retry(workspace: Workspace) -> None:
    client = workspace.client
    command = replace(
        _existing(workspace), credential_action="replace",
        authentication=StaticAuthentication(auth_type="static_bearer", header_type="custom", custom_header_name="X-Key"),
    )
    path, body = _prepare_update(workspace, command)
    before = _snapshot(workspace, command.connector_id)
    initial = client.get(path).json()
    assert initial["review_version"] == 0
    assert initial["current_authentication"]["header_type"] == "bearer"
    assert initial["current_endpoint_url"] == _ENDPOINT
    correction = _replacement()
    assert client.post(path + "/approve", json={
        **body, "endpoint_url": correction["endpoint_url"], "bearer_token": "unreviewed",
    }).status_code == 409
    reviewed = client.post(path + "/reprepare", json=correction)
    assert reviewed.status_code == 200 and reviewed.headers["cache-control"] == "no-store"
    assert reviewed.json() == {**initial, **correction, "review_version": 1}
    assert len(workspace.probe.commands) == 1
    replay = client.portal.call(workspace.service.prepare, command)
    assert isinstance(replay, PendingDownstreamSetup) and replay.authentication == command.authentication
    assert replay.endpoint_url == "" and str(replay.setup_id) == initial["setup_id"]
    assert client.portal.call(workspace.service.status_by_key, command.idempotency_key) == replay
    assert client.portal.call(workspace.service.prepare, replace(command, display_name="Other")) == SetupFailure("idempotency_conflict")
    assert client.get(path).json() == reviewed.json()
    assert _snapshot(workspace, command.connector_id) == before

    evidence = DiscoveryFailureEvidence(
        reason="downstream_http_error", stage="initialize", elapsed_ms=1,
        details=(DiscoveryHttpResponseEvidence(status_code=503),),
    )
    probe = ScriptedDownstreamMcpProbe([
        ProbeFailed(code="unreachable", evidence=evidence),
        ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=str(correction["endpoint_url"])),
    ])
    workspace.admin.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    approval = {**body, **correction, "review_version": 1, "display_name": "Final"}
    assert client.post(path + "/approve", json=approval).status_code == 422
    assert client.post(path + "/approve", json={**approval, "authentication": body["authentication"],
                                               "bearer_token": "unreviewed"}).status_code == 409
    assert not probe.commands
    failed = client.post(path + "/approve", json={**approval, "bearer_token": "browser-secret-one"})
    assert failed.status_code == 422 and "browser-secret" not in failed.text
    assert failed.json()["detail"]["code"] == "unreachable" and failed.json()["detail"]["retryable"]
    assert len(probe.commands) == 1
    assert _snapshot(workspace, command.connector_id) == before
    assert client.get(path).json() == reviewed.json()
    receipt = client.post(path + "/approve", json={**approval, "bearer_token": "browser-secret-two"})
    assert receipt.json() == {"status": "registered", "connector_id": command.connector_id, "authorization_mode": "shared"}
    assert client.post(path + "/approve", json=body).json() == receipt.json()
    assert client.post(path + "/reprepare", json={**correction, "review_version": 1}).status_code == 409
    assert [item.bearer_token.get_secret_value() for item in probe.commands] == ["browser-secret-one", "browser-secret-two"]
    saved = _snapshot(workspace, command.connector_id).definition
    assert saved.display_name == "Final" and saved.endpoint_url == correction["endpoint_url"] and saved.header_type == "basic"


def test_corrected_removal_discards_the_static_credential_and_anonymous_updates_preserve_none(workspace: Workspace) -> None:
    client = workspace.client
    command = _existing(workspace)
    path, body = _prepare_update(workspace, command)
    remove = {
        "authentication": NoAuthentication(auth_type="none").model_dump(), "credential_action": "remove",
        "endpoint_url": _ENDPOINT, "review_version": 0,
    }
    reviewed = client.post(path + "/reprepare", json=remove).raise_for_status().json()
    assert reviewed["credential_configured"] and reviewed["credential_action"] == "remove"
    assert reviewed["authentication"] == remove["authentication"]
    approval = {**body, **remove, "review_version": 1}
    assert client.post(path + "/approve", json={**approval, "bearer_token": "must-not-send"}).status_code == 422
    assert client.post(path + "/approve", json=approval).status_code == 200
    after = _snapshot(workspace, command.connector_id)
    assert not after.credential_configured and after.definition.auth_type == "none"
    path, body = _prepare_update(workspace, replace(command, idempotency_key=uuid4(), expected_revision=after.revision))
    assert client.post(path + "/reprepare", json=remove).status_code == 409
    preserve = {**remove, "credential_action": "preserve", "endpoint_url": "https://OTHER.example/mcp"}
    corrected = client.post(path + "/reprepare", json=preserve).raise_for_status().json()
    assert corrected["endpoint_url"] == "https://other.example/mcp"
    probe = ScriptedDownstreamMcpProbe([
        ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=corrected["endpoint_url"]),
    ])
    workspace.admin.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    assert client.post(path + "/approve", json={**body, **preserve, "review_version": 1}).status_code == 200
    assert [item.connection_type for item in workspace.probe.commands[1:] + probe.commands] == ["none", "none"]
    assert _snapshot(workspace, command.connector_id).definition.endpoint_url == corrected["endpoint_url"]


def test_reverting_to_original_settings_invalidates_both_stale_tabs(workspace: Workspace) -> None:
    client = workspace.client
    path, body = _prepare_update(workspace, _existing(workspace))
    revert = {key: body[key] for key in ("endpoint_url", "authentication", "credential_action")}
    assert client.post(path + "/reprepare", json=_replacement()).status_code == 200
    assert client.post(path + "/reprepare", json=_replacement()).status_code == 409
    reverted = client.post(path + "/reprepare", json={**revert, "review_version": 1})
    assert reverted.json()["review_version"] == 2
    for stale in (body, {**body, "review_version": 0}, {**body, "review_version": 1}):
        assert client.post(path + "/approve", json=stale).status_code == 409
    assert client.post(path + "/approve", json={**body, "review_version": 2}).status_code == 200
    assert len(workspace.probe.commands) == 1


def test_same_settings_reprepared_during_probe_fence_the_inflight_approval(workspace: Workspace) -> None:
    client = workspace.client
    command = _existing(workspace)
    path, body = _prepare_update(workspace, command)
    before = _snapshot(workspace, command.connector_id)
    assert client.post(path + "/reprepare", json=_replacement()).status_code == 200

    class CorrectingProbe:
        async def probe(self, configuration: DownstreamMcpConnectionConfiguration) -> ProbeCapabilities:
            await workspace.service.reprepare(
                UUID(path.rsplit("/", 1)[1]), ReprepareDownstreamSetup.model_validate({**_replacement(), "review_version": 1}),
            )
            return ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=configuration.endpoint_url)

    workspace.admin.dependency_overrides[get_downstream_connector_probe] = CorrectingProbe
    approval = {**body, **_replacement(), "review_version": 1, "bearer_token": "browser-secret"}
    assert client.post(path + "/approve", json=approval).status_code == 409
    assert client.get(path).json()["review_version"] == 2
    assert _snapshot(workspace, command.connector_id) == before


def test_reprepare_rejects_non_updates_secrets_and_unsupported_transitions(workspace: Workspace) -> None:
    client = workspace.client
    creation = f"/api/admin/connector-proposals/{workspace.pending.setup_id}"
    assert client.post(creation + "/reprepare", json=_replacement()).status_code == 409
    assert "review_version" not in client.get(creation).json()
    command = _existing(workspace)
    path, body = _prepare_update(workspace, command)
    route = path + "/reprepare"
    assert client.post(route, json=_replacement(), headers={"Origin": "https://other.example"}).status_code == 404
    for invalid in (
        {"bearer_token": ""}, {"bearer_token": "browser-secret"}, {"display_name": "Other"},
        {"endpoint_url": "https://browser-secret@tools.example/mcp"},
        {"endpoint_url": "https://tools.example/mcp?token=browser-secret"},
        {"endpoint_url": "https://tools.example/token/browser-secret"},
        {"authentication": {"auth_type": "unspecified"}},
        {"authentication": {"auth_type": "static_bearer", "header_type": "custom", "custom_header_name": ""}},
        {"endpoint_url": "http://localhost:9000/mcp"},
        {"authentication": {"auth_type": "static_bearer", "bearer_token": "browser-secret"}},
        {"review_version": -1}, {"review_version": "0"}, {"review_version": False},
    ):
        rejected = client.post(route, json={**_replacement(), **invalid})
        assert rejected.status_code == 422 and "browser-secret" not in rejected.text
        assert rejected.headers["cache-control"] == "no-store"
    assert client.post(route, json={key: value for key, value in _replacement().items() if key != "review_version"}).status_code == 422
    for invalid in (
        {"credential_action": "preserve", "authentication": body["authentication"]},
        {"credential_action": "preserve", "endpoint_url": _ENDPOINT},
        {"authentication": {"auth_type": "oauth", "authorization_mode": "shared"}},
        {"authentication": {"auth_type": "oauth", "authorization_mode": "personal"}},
    ):
        assert client.post(route, json={**_replacement(), **invalid}).status_code == 409
    assert client.get(path).json()["review_version"] == 0
    assert client.post(path + "/cancel").status_code == 200
    assert client.post(route, json=_replacement()).status_code == 409
    assert len(workspace.probe.commands) == 1


def test_missing_origin_denies_handoff_before_probe(workspace: Workspace) -> None:
    del workspace.client.headers["Origin"]
    response = workspace.client.post(_PATH, json=_payload("shared"))
    assert response.status_code == 404
    assert not workspace.probe.commands
