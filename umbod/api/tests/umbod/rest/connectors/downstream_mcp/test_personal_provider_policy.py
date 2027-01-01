from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


SECRET = "personal-policy-secret-must-not-be-reflected"


@pytest.fixture
def policy_settings(request: pytest.FixtureRequest) -> APISettings:
    return APISettings(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        connector_security={"configuration_secret": getattr(request, "param", "policy-encryption-key")},
        personal_connections={"enabled": True, "identity_namespace": "test:policy"},
    )


@pytest.fixture
def validation_client(downstream_routes: FastApiTestApplicationFactory, policy_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(admin_application(downstream_routes.create(), policy_settings)) as transport:
        yield transport


@pytest.fixture
def client(policy_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(create_app(settings=policy_settings)) as transport:
        yield transport


def confidential_settings() -> dict[str, object]:
    return {
        "requested_scopes": ["write", "read"],
        "client": {
            "kind": "preconfigured_confidential", "issuer_url": "https://issuer.example",
            "client_id": "client", "client_secret": SECRET,
            "token_endpoint_auth_method": "client_secret_basic",
        },
    }


def creation(settings: dict[str, object]) -> dict[str, object]:
    return {
        "metadata": {"display_name": "Policy", "capability_description": "Policy management", "public_path": "/mcp/proxies/policy"},
        "configuration": {"endpoint_url": "https://127.0.0.1/mcp", "oauth_configuration": settings},
    }


def test_configured_policy_creation_projection_rotation_and_cas(client: TestClient) -> None:
    created = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(confidential_settings()))
    assert created.status_code == 201
    assert SECRET not in created.text
    assert created.json()["connector"]["credential_configured"] is False
    assert created.json()["outcome"] == "unavailable"
    assert created.json()["setup"] is None
    assert created.headers["Cache-Control"] == "no-store"
    policy_url = f'/api/admin/connectors/mcp/{created.json()["connector"]["connector_id"]}/personal-oauth'
    current = client.get(policy_url)
    assert current.status_code == 200
    assert current.json() == created.json()
    assert current.headers["Cache-Control"] == "no-store"
    current_body = current.json()["policy"]
    assert current_body["requested_scopes"] == ["read", "write"]
    assert current_body["client"]["client_secret_configured"] is True
    assert "client_secret" not in current_body["client"]
    assert SECRET not in current.text
    unchanged_public = {"requested_scopes": ["read"], "client": {"kind": "dynamic_public"}}
    replaced = client.put(policy_url, json={"expected_revision": current_body["revision"], "settings": unchanged_public})
    assert replaced.status_code == 200
    assert replaced.headers["Cache-Control"] == "no-store"
    assert replaced.json()["outcome"] == "unavailable"
    assert replaced.json()["setup"] is None
    policy = replaced.json()["policy"]
    assert policy["client"] == {"kind": "dynamic_public"}
    assert policy["revision"] != current_body["revision"]
    stale = client.put(policy_url, json={"expected_revision": current_body["revision"], "settings": confidential_settings()})
    assert stale.status_code == 409
    assert stale.json() == {"detail": {"code": "personal_oauth_configuration_conflict"}}
    assert stale.headers["Cache-Control"] == "no-store"
    same = client.put(policy_url, json={"expected_revision": policy["revision"], "settings": unchanged_public})
    assert same.json()["policy"] == policy


def test_invalid_scope_policies_are_rejected_without_creation(validation_client: TestClient) -> None:
    settings = {"requested_scopes": ["read write"], "client": {"kind": "dynamic_public"}}
    response = validation_client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(settings))
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_personal_oauth_configuration"}}
    inventory = validation_client.get("/api/admin/connectors/inventory?kind=downstream_mcp")
    assert inventory.status_code == 200
    assert inventory.json()["items"][0]["connectors"] == []


@pytest.mark.parametrize("invalidity", ("extra", "unknown_kind", "bad_id", "bad_issuer", "unsupported_method", "missing_secret", "metadata", "bad_scopes"))
def test_invalid_confidential_requests_never_reflect_secret_inputs(validation_client: TestClient, invalidity: str) -> None:
    settings = confidential_settings()
    request = creation(settings)
    configured_client = settings["client"]
    assert isinstance(configured_client, dict)
    if invalidity == "extra":
        settings["unexpected"] = SECRET
    elif invalidity == "unknown_kind":
        configured_client["kind"] = "unknown"
    elif invalidity == "bad_id":
        configured_client["client_id"] = "\n"
    elif invalidity == "bad_issuer":
        configured_client["issuer_url"] = "http://issuer.example"
    elif invalidity == "unsupported_method":
        configured_client["token_endpoint_auth_method"] = "private_key_jwt"
    elif invalidity == "missing_secret":
        configured_client.pop("client_secret")
        settings["extra_secret"] = SECRET
    elif invalidity == "metadata":
        request["metadata"] = {"display_name": "", "unexpected": SECRET}
    else:
        settings["requested_scopes"] = ["invalid scope"]
    response = validation_client.post("/api/admin/connectors/mcp/personal-oauth", json=request)
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_personal_oauth_configuration"}}
    assert SECRET not in response.text
    inventory = validation_client.get("/api/admin/connectors/inventory?kind=downstream_mcp")
    assert inventory.status_code == 200
    assert inventory.json()["items"][0]["connectors"] == []


def test_invalid_confidential_scopes_leave_current_public_policy_unchanged(client: TestClient) -> None:
    initial = {"requested_scopes": ["read"], "client": {"kind": "dynamic_public"}}
    created = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(initial))
    assert created.status_code == 201
    url = f'/api/admin/connectors/mcp/{created.json()["connector"]["connector_id"]}/personal-oauth'
    current = client.get(url)
    assert current.status_code == 200
    policy = current.json()["policy"]
    assert policy["client"] == initial["client"]
    settings = confidential_settings()
    settings["requested_scopes"] = ["read write"]
    response = client.put(url, json={"expected_revision": policy["revision"], "settings": settings})
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_personal_oauth_configuration"}}
    assert SECRET not in response.text
    fresh = client.get(url)
    assert fresh.status_code == 200
    assert fresh.json()["policy"] == policy
    assert SECRET not in fresh.text


@pytest.mark.parametrize("policy_settings", [""], indirect=True)
def test_confidential_writes_require_encryption_before_creation(client: TestClient) -> None:
    response = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(confidential_settings()))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "personal_oauth_encryption_required"
    assert response.headers["Cache-Control"] == "no-store"
    assert SECRET not in response.text
    assert client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"] == []


@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post"])
def test_dynamic_confidential_configuration_has_safe_projection_and_explicit_reconfiguration(client: TestClient, method: str) -> None:
    settings = {"requested_scopes": ["read"], "client": {
        "kind": "dynamic_confidential", "approved_issuers": ["https://issuer.example"],
        "token_endpoint_auth_method": method,
    }}
    created = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(settings))
    assert created.status_code == 201
    url = f'/api/admin/connectors/mcp/{created.json()["connector"]["connector_id"]}/personal-oauth'
    current = client.get(url).json()["policy"]
    assert current["client"] == settings["client"]
    assert "client_secret" not in current["client"]
    assert "client_id" not in current["client"]
    replaced = client.put(url, json={"expected_revision": current["revision"], "settings": settings})
    assert replaced.status_code == 200
    assert replaced.json()["policy"]["revision"] != current["revision"]


@pytest.mark.parametrize("policy_settings", [""], indirect=True)
def test_dynamic_confidential_requires_root_encryption_secret(client: TestClient) -> None:
    settings = {"requested_scopes": [], "client": {"kind": "dynamic_confidential", "token_endpoint_auth_method": "client_secret_basic"}}
    response = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(settings))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "personal_oauth_encryption_required"


@pytest.mark.parametrize("extra", [{"client_secret": SECRET}, {"client_id": "forbidden"}])
def test_dynamic_confidential_rejects_admin_supplied_credentials(validation_client: TestClient, extra: dict[str, str]) -> None:
    settings = {"requested_scopes": [], "client": {
        "kind": "dynamic_confidential", "token_endpoint_auth_method": "client_secret_basic", **extra,
    }}
    result = validation_client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(settings))
    assert result.status_code == 422
    assert SECRET not in result.text


def test_public_clients_reject_secrets_and_personal_write_json_errors_are_sanitized(client: TestClient) -> None:
    settings = confidential_settings()
    configured_client = settings["client"]
    assert isinstance(configured_client, dict)
    configured_client["kind"] = "preconfigured_public"
    response = client.post("/api/admin/connectors/mcp/personal-oauth", json=creation(settings))
    assert response.status_code == 422
    assert SECRET not in response.text
    malformed = client.post("/api/admin/connectors/mcp/personal-oauth", content='{"client_secret":"' + SECRET + '",', headers={"Content-Type": "application/json"})
    assert malformed.status_code == 422
    assert malformed.headers["Cache-Control"] == "no-store"
    assert SECRET not in malformed.text
