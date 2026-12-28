import json
import logging
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Never
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.application_failures import CapturingApplicationFailures
from tests.support.personal_oauth_setup import SuccessfulSetupProvider, enable_api_setup, install_setup_provider
from tests.umbod.rest.connectors.downstream_mcp.personal_connections.connection_http import create_connector
from tests.umbod.rest.connectors.downstream_mcp.personal_connections.test_personal_oauth_routes import (
    OAuthApi, oauth_api as oauth_api, unseeded_oauth_api as unseeded_oauth_api,
)
from tests.umbod.rest.connectors.downstream_mcp.personal_connections.test_oauth_diagnostics import discovery_responses, response
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.callback import CallbackURLPolicy
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.setup import DiscoveredPersonalOAuthSetupProvider
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.transport import InMemoryOAuthHttpTransport
from umbod.core.connectors.downstream_mcp.personal.oauth.authorization.models import PersonalOAuthProviderFailure
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureEvidence
from umbod.core.invocation.diagnostics import NoDownstreamResponse
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.models import DiscoverPersonalOAuthSetup, PersonalOAuthSetupDiscovery, PersonalOAuthSetupValidation, ValidatePersonalOAuthSetup
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_diagnostics import get_oauth_application_failures
from umbod.rest.connectors.downstream_mcp.personal_oauth_setup import SetupProviderFactory, get_setup_provider
from .personal_catalogue_http import client as client, payload, validation_client as validation_client


class RecordingSetupProvider(SuccessfulSetupProvider):
    def __init__(self) -> None:
        self.discoveries: list[DiscoverPersonalOAuthSetup] = []
        self.validations: list[ValidatePersonalOAuthSetup] = []
        self.failures: list[Exception] = []

    async def discover(self, command: DiscoverPersonalOAuthSetup) -> PersonalOAuthSetupDiscovery:
        self.discoveries.append(command)
        return await super().discover(command)

    async def validate(self, command: ValidatePersonalOAuthSetup) -> PersonalOAuthSetupValidation:
        self.validations.append(command)
        if self.failures:
            raise self.failures.pop(0)
        return await SuccessfulSetupProvider().validate(command)


@dataclass(frozen=True)
class SetupApi:
    client: TestClient
    provider: RecordingSetupProvider
    url: str


@pytest.fixture
def validation_setup_api(validation_client: TestClient) -> SetupApi:
    return _setup_api(validation_client)


def _setup_api(client: TestClient) -> SetupApi:
    app = client.app
    if not isinstance(app, FastAPI):
        raise TypeError("Expected API application")
    admin = next(route.app for route in app.routes if getattr(route, "path", "") == "/api/admin")
    provider = RecordingSetupProvider()

    enable_api_setup(admin)
    install_setup_provider(admin, provider)
    return SetupApi(client, provider, f"/api/admin/connectors/mcp/{uuid4()}/personal-oauth")


CREATE_URL = "/api/admin/connectors/mcp/personal-oauth"


def test_create_checks_once_and_get_returns_same_unpublished_overview_without_io(client: TestClient) -> None:
    api = _setup_api(client)
    created = client.post(CREATE_URL, json=payload())
    assert created.status_code == 201
    assert created.headers["Cache-Control"] == "no-store"
    body = created.json()
    assert set(body) == {"connector", "policy", "setup", "outcome"}
    assert body["outcome"] == "ready"
    assert body["connector"]["publication_status"] == "unpublished"
    connector_id = body["connector"]["connector_id"]
    assert connector_id == body["policy"]["connector_id"] == body["setup"]["connector_id"]
    assert body["setup"]["policy_revision"] == body["policy"]["revision"]
    assert body["setup"]["state"]["status"] == "validated"
    assert body["setup"]["state"]["checked_at"]
    assert "authorization_url" not in created.text
    result = client.get(f"/api/admin/connectors/mcp/{connector_id}/personal-oauth", headers={"Host": "untrusted.example"})
    assert result.status_code == 200
    assert result.json() == body
    assert "untrusted" not in result.json()["setup"]["redirect_uri"]
    assert result.headers["Cache-Control"] == "no-store"
    assert api.provider.discoveries == []
    assert len(api.provider.validations) == 1


def test_replace_timeout_keeps_saved_policy_and_check_retries_without_replacing(client: TestClient) -> None:
    api = _setup_api(client)
    created = client.post(CREATE_URL, json=payload()).raise_for_status().json()
    connector_id = created["connector"]["connector_id"]
    url = f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"
    publication = f"/api/admin/connectors/downstream_mcp/{connector_id}/publish"
    api.provider.failures.append(TimeoutError("sentinel-token"))
    settings = {"requested_scopes": ["read"], "client": {"kind": "dynamic_public"}}
    replaced = client.put(url, json={"expected_revision": created["policy"]["revision"], "settings": settings})
    assert replaced.status_code == 200
    assert replaced.headers["Cache-Control"] == "no-store"
    assert "sentinel-token" not in replaced.text
    saved = replaced.json()
    assert saved["outcome"] == "failed"
    assert saved["policy"]["revision"] != created["policy"]["revision"]
    assert saved["policy"]["requested_scopes"] == ["read"]
    assert saved["setup"]["policy_revision"] == saved["policy"]["revision"]
    assert saved["setup"]["state"]["reason"] == "timeout"
    assert client.get(url).json() == saved
    rejected = client.post(publication)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "personal_oauth_setup_required"
    request = {"expected_revision": saved["setup"]["revision"]}
    checked = client.post(url + "/check", json=request)
    assert checked.status_code == 200
    assert checked.headers["Cache-Control"] == "no-store"
    assert checked.json()["outcome"] == "ready"
    assert checked.json()["policy"] == saved["policy"]
    assert checked.json()["setup"]["revision"] != request["expected_revision"]
    assert client.post(publication).status_code == 200
    assert len(api.provider.validations) == 3
    assert api.provider.discoveries == []


def test_issuer_mismatch_discovery_does_not_approve_issuer_scopes_or_publication(client: TestClient) -> None:
    api = _setup_api(client)
    api.provider.failures.append(PersonalOAuthProviderFailure(OAuthFailureEvidence(
        stage="discovery", reason="issuer_mismatch", downstream_response=NoDownstreamResponse(),
    )))
    request = payload()
    settings = {"requested_scopes": ["read"], "client": {
        "kind": "preconfigured_public", "client_id": "client", "issuer_url": "https://previous.example",
    }}
    request["configuration"]["oauth_configuration"] = settings
    result = client.post(CREATE_URL, json=request)
    assert result.status_code == 201
    body = result.json()
    assert body["outcome"] == "changes_required"
    assert body["setup"]["state"]["status"] == "discovered"
    assert body["setup"]["state"]["discovery"]["issuer_url"] == "https://issuer.example"
    assert body["policy"]["client"] == settings["client"]
    assert body["policy"]["requested_scopes"] == ["read"]
    assert client.post(f'/api/admin/connectors/downstream_mcp/{body["connector"]["connector_id"]}/publish').status_code == 409


def test_provider_initialization_failure_after_commit_requires_refresh_without_resubmission(client: TestClient) -> None:
    admin = next(route.app for route in client.app.routes if getattr(route, "path", "") == "/api/admin")
    enable_api_setup(admin)
    attempts: list[str] = []

    def unavailable() -> SetupProviderFactory:
        def fail() -> Never:
            attempts.append("open")
            raise RuntimeError("sentinel-token")

        return fail

    admin.dependency_overrides[get_setup_provider] = unavailable
    created = client.post(CREATE_URL, json=payload())
    assert created.status_code == 201
    assert created.headers["Cache-Control"] == "no-store"
    assert "sentinel-token" not in created.text
    saved = created.json()
    assert set(saved) == {"connector_id", "saved_revision", "outcome"}
    assert saved["outcome"] == "refresh_required"
    url = f'/api/admin/connectors/mcp/{saved["connector_id"]}/personal-oauth'
    current = client.get(url).raise_for_status().json()
    assert current["policy"]["revision"] == saved["saved_revision"]
    assert current["outcome"] == "required"
    assert current["setup"]["state"] == {"status": "required"}
    assert attempts == ["open"]


@pytest.fixture
def created_oauth_api(unseeded_oauth_api: OAuthApi) -> OAuthApi:
    api = unseeded_oauth_api
    return replace(api, connector_id=create_connector(api.client, api.admin_headers, "oauth-personal"))


def test_explicit_check_provider_initialization_failure_is_private_and_reported_once(
    created_oauth_api: OAuthApi, caplog: pytest.LogCaptureFixture,
) -> None:
    admin = next(route.app for route in created_oauth_api.app.routes if getattr(route, "path", "") == "/api/admin")
    captured = CapturingApplicationFailures()
    admin.dependency_overrides[get_oauth_application_failures]().connect("test.setup.capture", captured.send)

    def unavailable() -> SetupProviderFactory:
        def fail() -> Never:
            raise RuntimeError("sentinel-token")

        return fail

    admin.dependency_overrides[get_setup_provider] = unavailable
    url = f"/api/admin/connectors/mcp/{created_oauth_api.connector_id}/personal-oauth"
    revision = created_oauth_api.client.get(url, headers=created_oauth_api.admin_headers).json()["setup"]["revision"]
    result = created_oauth_api.client.post(url + "/check", headers=created_oauth_api.admin_headers, json={"expected_revision": revision})
    assert result.status_code == 500
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json() == {"detail": {"code": "personal_oauth_setup_failed"}}
    event, = captured.events
    attributes = dict(event.attributes)
    assert attributes["operation"] == "validate_setup"
    assert attributes["connector.id_hash"] == sha256(created_oauth_api.connector_id.encode()).hexdigest()
    assert attributes["oauth.stage"] == "discovery"
    assert attributes["oauth.reason"] == "unexpected_failure"
    assert "sentinel-token" not in repr(event) + caplog.text + result.text
    record, = [record for record in caplog.records if record.name == "umbod.application.failure"]
    assert record.exc_info is None
    assert "sentinel-token" not in repr(vars(record))


def test_explicit_check_classified_timeout_remains_a_failed_overview(client: TestClient) -> None:
    api = _setup_api(client)
    created = client.post(CREATE_URL, json=payload()).raise_for_status().json()
    api.provider.failures.append(TimeoutError("sentinel-token"))
    url = f'/api/admin/connectors/mcp/{created["connector"]["connector_id"]}/personal-oauth/check'
    result = client.post(url, json={"expected_revision": created["setup"]["revision"]})
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json()["outcome"] == "failed"
    assert result.json()["setup"]["state"]["reason"] == "timeout"
    assert "sentinel-token" not in result.text


def test_disabled_oauth_rejects_check_without_running_provider(client: TestClient) -> None:
    created = client.post(CREATE_URL, json=payload()).raise_for_status().json()
    assert created["outcome"] == "unavailable"
    assert created["setup"] is None
    url = f'/api/admin/connectors/mcp/{created["connector"]["connector_id"]}/personal-oauth/check'
    result = client.post(url, json={"expected_revision": "legacy"})
    assert result.status_code == 404
    assert result.json() == {"detail": {"code": "personal_oauth_unavailable"}}
    assert result.headers["Cache-Control"] == "no-store"


def test_removed_setup_routes_are_not_aliases(client: TestClient) -> None:
    api = _setup_api(client)
    created = client.post(CREATE_URL, json=payload()).raise_for_status().json()
    old = f'/api/admin/connectors/mcp/{created["connector"]["connector_id"]}/personal-oauth/setup'
    assert client.get(old).status_code == 404
    for operation in ("validation", "discovery"):
        assert client.post(f"{old}/{operation}", json={"expected_revision": created["setup"]["revision"]}).status_code == 404
    assert len(api.provider.validations) == 1
    assert api.provider.discoveries == []


@pytest.mark.parametrize("body", [{}, {"expected_revision": "x", "status": "validated"}, {"expected_revision": "x", "endpoint_url": "https://sentinel.example"}, {"expected_revision": 123}, {"expected_revision": ""}, {"expected_revision": "x" * 129}, None, []])
def test_setup_rejects_forged_or_unbounded_inputs_without_reflection(validation_setup_api: SetupApi, body: object) -> None:
    result = validation_setup_api.client.post(validation_setup_api.url + "/check", json=body)
    assert result.status_code == 422
    assert result.json() == {"detail": {"code": "invalid_personal_oauth_setup"}}
    assert "sentinel" not in result.text
    assert validation_setup_api.provider.discoveries == validation_setup_api.provider.validations == []


@pytest.mark.parametrize("body,status", [
    pytest.param(b'{"expected_revision":"x","client_secret":"sentinel-secret"}', 422, id="forged-secret"),
    pytest.param(b'{"expected_revision":"sentinel"', 422, id="malformed"),
    pytest.param(b" " * 2049, 413, id="oversized"),
])
def test_mounted_setup_rejects_private_or_oversized_input_before_provider_io(
    client: TestClient, body: bytes, status: int,
) -> None:
    api = _setup_api(client)
    result = client.post(api.url + "/check", content=body, headers={"Content-Type": "application/json"})
    assert result.status_code == status
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json() == {"detail": {"code": "invalid_personal_oauth_setup"}}
    assert "sentinel" not in result.text
    assert api.provider.discoveries == api.provider.validations == []


def test_check_unknown_connector_accepts_boundary_input_without_provider_io(client: TestClient) -> None:
    api = _setup_api(client)
    body = json.dumps({"expected_revision": "x" * 128}).encode().ljust(2048)
    result = client.post(api.url + "/check", content=body, headers={"Content-Type": "application/json"})
    assert result.status_code == 404
    assert result.json() == {"detail": {"code": "personal_oauth_setup_unavailable"}}
    assert result.headers["Cache-Control"] == "no-store"
    assert api.provider.validations == api.provider.discoveries == []


def test_setup_rejects_stale_revision_without_provider_io(client: TestClient) -> None:
    api = _setup_api(client)
    created = client.post(CREATE_URL, json=payload()).raise_for_status().json()
    url = f'/api/admin/connectors/mcp/{created["connector"]["connector_id"]}/personal-oauth/check'
    result = client.post(url, json={"expected_revision": "stale"})
    assert result.status_code == 409
    assert result.headers["Cache-Control"] == "no-store"
    assert result.json() == {"detail": {"code": "personal_oauth_setup_conflict"}}
    assert len(api.provider.validations) == 1
    assert api.provider.discoveries == []


def test_setup_is_admin_only_and_not_mounted_on_personal_api(oauth_api: OAuthApi) -> None:
    url = f"/api/admin/connectors/mcp/{oauth_api.connector_id}/personal-oauth"
    non_admin = {"X-Access": json.dumps({"signature": "trusted", "claims": {"sub": "alice", "groups": ["team"]}})}
    for headers, status in (({}, 401), (non_admin, 403)):
        for rejected in (
            oauth_api.client.get(url, headers=headers),
            oauth_api.client.post(url + "/check", headers=headers, json={"expected_revision": "legacy"}),
            oauth_api.client.post(CREATE_URL, headers=headers, json=payload()),
            oauth_api.client.put(url, headers=headers, json={"expected_revision": "legacy", "settings": {}}),
        ):
            assert rejected.status_code == status
            assert rejected.headers["Cache-Control"] == "no-store"
    personal = url.replace("/api/admin/", "/api/me/")
    assert oauth_api.client.get(personal, headers={"X-Access": "alice"}).status_code == 404


def test_real_provider_validation_checks_metadata_without_registration_or_warning(created_oauth_api: OAuthApi, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    admin = next(route.app for route in created_oauth_api.app.routes if getattr(route, "path", "") == "/api/admin")
    transport = InMemoryOAuthHttpTransport(discovery_responses() + [response({"client_id": "sentinel-client", "scope": "candidate.read", "redirect_uris": ["http://localhost:18010/api/oauth/downstream-mcp/callback"], "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"], "response_types": ["code"]}, status=201)])
    provider = DiscoveredPersonalOAuthSetupProvider(CallbackURLPolicy.LOCAL_DEVELOPMENT, transport)

    install_setup_provider(admin, provider)
    captured = CapturingApplicationFailures()
    admin.dependency_overrides[get_oauth_application_failures]().connect("test.setup.capture", captured.send)
    url = f"/api/admin/connectors/mcp/{created_oauth_api.connector_id}/personal-oauth"
    revision = created_oauth_api.client.get(url, headers=created_oauth_api.admin_headers).json()["setup"]["revision"]
    result = created_oauth_api.client.post(url + "/check", headers=created_oauth_api.admin_headers, json={"expected_revision": revision})
    assert result.status_code == 200
    state = result.json()["setup"]["state"]
    assert state["status"] == "validated"
    assert state["result"]["scope_source"] == "not_checked"
    assert state["result"]["returned_scopes"] == []
    assert captured.events == []
    assert [request.method for request in transport.requests] == ["GET", "GET"]
    assert not [record for record in caplog.records if record.name == "umbod.application.failure"]
    assert "sentinel-client" not in result.text
