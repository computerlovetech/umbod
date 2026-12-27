from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.umbod.rest.connectors.review_workspace import WorkspaceVerifier, browser_html
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint, PersonalOAuthPrefill
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupService, PendingPersonalCreation, PendingPersonalReplacement, PrepareDownstreamSetup, PreparePersonalReplacement,
)
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup
from umbod.core.connectors.downstream_mcp.setup.authentication import OAuthAuthentication
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewMechanism, SetupActor, SetupOwner
from umbod.core.connectors.setup import utc_now
from umbod.hosting import review_host
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories

from .personal_catalogue_http import create_catalogue_settings, forbid_probe, payload


_MCP = "/api/admin/connectors/mcp"
_PERSONAL = _MCP + "/personal-oauth"
_MACHINE = {"Authorization": "Bearer machine@clients"}


async def _discover(endpoint: str) -> ManualHint:
    return ManualHint(reason="unsupported")


Workspace = tuple[TestClient, ConnectorApiDependencyFactories, SetupOwner]
Replacement = tuple[TestClient, str, dict[str, object]]


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Workspace]:
    settings = create_catalogue_settings(tmp_path, monkeypatch, True)
    origin = settings.endpoints.site_base_url
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, ())
    app = create_app_with_dependency_factories(factories, admin_verifier=WorkspaceVerifier())
    admin = next(route.app for route in app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    monkeypatch.setattr(review_host, "browser_html", browser_html)
    forbid_probe(admin)
    owner = SetupOwner(
        actor=SetupActor(workspace_origin=origin, issuer="https://identity.example/", subject="initiator"),
        client_id="private-client",
    )
    with TestClient(app, base_url=origin, headers={"Authorization": "Bearer reviewer"}) as client:
        client.headers.update({"Origin": origin, "X-Umbod-Web-Request": "1"})
        yield client, factories, owner


@pytest.fixture
def review(workspace: Workspace, request: pytest.FixtureRequest) -> tuple[TestClient, str]:
    client, factories, owner = workspace
    service = DownstreamSetupService(factories.persistence_runtime.database, clock=utc_now)
    mechanism: ReviewMechanism = getattr(request, "param", "browser_review")

    async def prepare() -> PendingPersonalCreation:
        proposal = await service.prepare_personal(
            PrepareDownstreamSetup(
                "https://suggested.example/mcp", "Proposed", uuid4(), "", "", "",
                authentication=OAuthAuthentication(auth_type="oauth", authorization_mode="personal"),
                personal_oauth=PersonalOAuthPrefill(requested_scopes=()),
            ),
            owner=owner, mechanism=mechanism, discover=_discover,
        )
        assert isinstance(proposal, PendingPersonalCreation)
        return proposal

    return client, f"/api/admin/connector-proposals/{client.portal.call(prepare).setup_id}"


@pytest.fixture
def replacement(workspace: Workspace) -> Replacement:
    client, factories, owner = workspace
    saved = client.post(_PERSONAL, json=payload()).raise_for_status().json()
    identifier = saved["connector"]["connector_id"]
    database = factories.persistence_runtime.database
    snapshot = client.portal.call(inspect_downstream_setup, database, identifier)
    assert isinstance(snapshot, DownstreamSnapshot)
    service = DownstreamSetupService(database, clock=utc_now, cipher=factories.connector_ciphers.downstream_mcp)

    async def prepare() -> PendingPersonalReplacement:
        proposal = await service.prepare_personal(
            PreparePersonalReplacement(
                identifier, snapshot.revision, saved["policy"]["revision"], uuid4(), PersonalOAuthPrefill(requested_scopes=("read",)),
            ),
            owner=owner, mechanism="browser_review", discover=_discover,
        )
        assert isinstance(proposal, PendingPersonalReplacement)
        return proposal

    pending = client.portal.call(prepare)
    return client, f"/api/admin/connector-proposals/{pending.setup_id}", {
        "expected_revision": snapshot.revision, "expected_policy_revision": saved["policy"]["revision"],
        "review_version": 0, "confirm_replacement": True,
        "settings": {"requested_scopes": ["corrected"], "client": {"kind": "dynamic_public"}},
    }


def test_replacement_is_bound_to_the_reviewed_target_and_human_settings(replacement: Replacement) -> None:
    client, path, body = replacement
    assert client.get(path + "/review").text == "<html>Personal review</html>"
    pending = client.get(path).raise_for_status().json()
    assert set(pending) == {
        "status", "operation", "setup_id", "expires_at", "mechanism", "connector_id", "display_name", "endpoint_url",
        "expected_revision", "expected_policy_revision", "review_version", "policy", "personal_oauth",
    }
    assert pending["policy"]["revision"] == body["expected_policy_revision"]
    assert pending["personal_oauth"]["prefill"] == {"requested_scopes": ["read"]}
    approve = path + "/approve"
    for stale in ({"expected_revision": "a" * 64}, {"expected_policy_revision": "changed"}):
        assert client.post(approve, json=body | stale).json() == {"detail": {"code": "personal_oauth_configuration_conflict"}}
    result = client.post(approve, json=body)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert result.json()["policy"]["requested_scopes"] == ["corrected"]
    assert client.post(approve, json=body).status_code == 409
    receipt = client.get(path).json()
    assert receipt["status"] == "registered" and receipt["connector_id"] == pending["connector_id"]


def test_replacement_rejects_mixed_authority_and_malformed_credentials_privately(
    replacement: Replacement,
) -> None:
    client, path, body = replacement
    approve = path + "/approve"
    header = {"X-Umbod-Setup-Id": path.rsplit("/", 1)[1]}
    assert client.post(_PERSONAL, headers=header, json=payload()).status_code == 409
    assert client.post(approve, headers=header, json=body).status_code == 404
    assert client.post(approve, headers=_MACHINE, json=body).status_code == 404
    assert client.get(path, headers=_MACHINE).status_code == 404
    assert client.post(path + "/reprepare", json={
        "endpoint_url": "https://personal.example/mcp", "authentication": {"auth_type": "none"},
        "review_version": 0, "credential_action": "remove",
    }).status_code == 404
    for invalid in (
        {"confirm_replacement": 1}, {"confirm_replacement": False}, {"review_version": False},
        {"bearer_token": "private"}, {"settings": {"client_secret": "private"}},
    ):
        rejected = client.post(approve, json=body | invalid)
        assert rejected.status_code == 422 and rejected.headers["cache-control"] == "no-store"
        assert rejected.json() == {"detail": {"code": "invalid_personal_oauth_configuration"}}
    assert client.get(path).json()["status"] == "waiting_for_user"


def test_other_administrator_registers_personal_and_reconciles_without_identity(review: tuple[TestClient, str]) -> None:
    client, path = review
    origin = client.headers.pop("Origin")
    shell = client.get(path + "/review", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert shell.text == "<html>Personal review</html>"
    assert "frame-ancestors 'none'" in shell.headers["content-security-policy"]
    client.headers["Origin"] = origin
    pending = client.get(path).json()
    assert pending["authentication"] == {"auth_type": "oauth", "authorization_mode": "personal"}
    assert pending["personal_oauth"] == {
        "prefill": {"requested_scopes": []}, "metadata": {"kind": "manual_required", "reason": "unsupported"},
        "impact": "new_connector",
    }
    body = payload()
    body["configuration"]["oauth_configuration"] = {"requested_scopes": [], "client": {"kind": "dynamic_public"}}
    saved = client.post(_PERSONAL, headers={"X-Umbod-Setup-Id": pending["setup_id"]}, json=body)
    assert saved.status_code == 201 and saved.json()["outcome"] == "unavailable"
    receipt = client.get(path)
    assert receipt.json() == {
        "status": "registered", "setup_id": pending["setup_id"], "mechanism": "browser_review",
        "connector_id": saved.json()["connector"]["connector_id"], "authorization_mode": "personal",
    }
    assert receipt.headers["cache-control"] == saved.headers["cache-control"] == "no-store"
    assert client.get(path + "/review").text == "<html>Personal review</html>"


@pytest.mark.parametrize("review", ["embedded_review"], indirect=True)
def test_only_human_can_cancel_embedded_review_without_browser_fallback(review: tuple[TestClient, str]) -> None:
    client, path = review
    assert client.get(path + "/review").status_code == 404
    assert client.get(path, headers=_MACHINE).status_code == 404
    assert client.post(path + "/cancel", headers=_MACHINE).status_code == 404
    assert client.post(path + "/cancel", headers={"X-Umbod-Web-Request": "0"}).status_code == 404
    assert client.post(path + "/cancel", json={}).status_code == 422
    cancelled = client.post(path + "/cancel")
    assert cancelled.json() == client.get(path).json() == {
        "setup_id": path.rsplit("/", 1)[1], "status": "needs_attention", "mechanism": "embedded_review", "reason": "cancelled",
    }


def test_personal_handoff_cannot_be_consumed_by_other_writes_or_implicit_settings(review: tuple[TestClient, str]) -> None:
    client, path = review
    target = {"X-Umbod-Setup-Id": path.rsplit("/", 1)[1]}
    shared = payload()
    shared["configuration"]["auth_mode"] = "none"
    assert client.post(_MCP, headers=target, json=shared).status_code == 409
    assert client.post(path + "/approve", json={}).status_code == 404
    correction = {
        "endpoint_url": shared["configuration"]["endpoint_url"], "authentication": {"auth_type": "none"},
        "review_version": 0, "credential_action": "remove",
    }
    assert client.post(path + "/reprepare", json=correction).status_code == 404
    assert client.post(_PERSONAL, headers=target, json=payload()).status_code == 422
    assert client.get(path).json()["status"] == "waiting_for_user"


def test_invalid_handoff_headers_and_duplicate_keys_are_private_precommit_failures(review: tuple[TestClient, str]) -> None:
    client, path = review
    header = ("X-Umbod-Setup-Id", path.rsplit("/", 1)[1])
    body = payload()
    body["configuration"]["oauth_configuration"] = {"requested_scopes": [], "client": {"kind": "dynamic_public"}}
    denied = client.post(_PERSONAL, headers=[header, *_MACHINE.items()], json=body)
    assert denied.status_code == 409
    duplicate = client.post(_PERSONAL, headers=[header, header], json=body)
    assert duplicate.status_code == 422
    invalid = client.post(
        _PERSONAL, headers=[header, ("Content-Type", "application/json")],
        content=b'{"metadata":"sensitive","metadata":{}}',
    )
    assert invalid.json() == {"detail": {"code": "invalid_connector_setup_request"}}
    assert invalid.headers["cache-control"] == "no-store"
    assert client.get(path).json()["status"] == "waiting_for_user"
