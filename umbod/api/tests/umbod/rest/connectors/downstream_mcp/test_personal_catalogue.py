from tests.umbod.rest.connectors.deletion_review_http import DeletionReviewHttp
from tests.support.connector_grant_http import connector_grants_path, group_instance_id, patch_connector_grants
from tests.support.personal_oauth_setup import enable_api_setup
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .personal_catalogue_http import (
    client as client,
    validation_client as validation_client,
    payload,
)


def test_creation_without_probe_returns_unpublished_unknown_and_no_credentials(client: TestClient) -> None:
    response = client.post("/api/admin/connectors/mcp/personal-oauth", json=payload())
    assert response.status_code == 201
    body = response.json()["connector"]
    assert body["authorization_mode"] == "personal"
    assert body["auth_mode"] == "oauth"
    assert body["credential_configured"] is False
    assert body["publication_status"] == "unpublished"
    assert body["health"]["status"] == "unknown"
    assert client.get(f'/api/admin/connectors/downstream_mcp/{body["connector_id"]}/capabilities?include=tools').json()["tools"] == []
    assert client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"][0]["authorization_mode"] == "personal"


@pytest.mark.parametrize("client", [False], indirect=True)
def test_disabled_policy_prevents_creation_without_writes(client: TestClient) -> None:
    response = client.post("/api/admin/connectors/mcp/personal-oauth", json=payload())
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "personal_connections_unavailable"}}
    assert response.headers["Cache-Control"] == "no-store"
    url = "/api/admin/connectors/mcp/missing/personal-oauth"
    settings = {"requested_scopes": [], "client": {"kind": "dynamic_public"}}
    for result in (client.get(url), client.put(url, json={"expected_revision": "legacy", "settings": settings})):
        assert result.status_code == 404
        assert result.json() == response.json()
        assert result.headers["Cache-Control"] == "no-store"
    check = client.post(url + "/check", json={"expected_revision": "legacy"})
    assert check.status_code == 404
    assert check.headers["Cache-Control"] == "no-store"
    assert client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json() == {"items": [{"kind": "downstream_mcp", "status": "available", "connectors": []}]}


def test_duplicate_path_is_rejected_without_second_definition(client: TestClient) -> None:
    assert client.post("/api/admin/connectors/mcp/personal-oauth", json=payload()).status_code == 201
    assert client.post("/api/admin/connectors/mcp/personal-oauth", json=payload()).status_code == 409
    assert len(client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json()["items"][0]["connectors"]) == 1


@pytest.mark.parametrize("section,field", [("configuration", "authorization"), ("configuration", "bearer_token"), ("metadata", "owner_id"), ("configuration", "authorization_mode")])
def test_credentials_and_ownership_fields_are_rejected(
    validation_client: TestClient, section: str, field: str
) -> None:
    request = payload()
    request[section][field] = "secret"
    assert validation_client.post("/api/admin/connectors/mcp/personal-oauth", json=request).status_code == 422
    assert validation_client.get("/api/admin/connectors/inventory?kind=downstream_mcp").json() == {"items": [{"kind": "downstream_mcp", "status": "available", "connectors": []}]}


def test_publication_allows_group_connector_assignment_without_capabilities(client: TestClient) -> None:
    app = cast(FastAPI, client.app)
    enable_api_setup(next(route.app for route in app.routes if getattr(route, "path", "") == "/api/admin"))
    connector_id = client.post("/api/admin/connectors/mcp/personal-oauth", json=payload()).json()["connector"]["connector_id"]
    target_url = "/api/admin/permissions/assignable-targets"
    assert client.get(target_url).json() == {"connectors": [], "capabilities": []}
    assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").status_code == 200
    assert client.get(target_url).json() == {
        "connectors": [{
            "connector_id": connector_id, "display_name": "Personal", "icon_url": "",
            "direct_only": False, "exposure": {"revision": 0, "default_mode": "direct"},
        }],
        "capabilities": [],
    }
    assert client.post("/api/admin/groups", json={"group_id": "team"}).status_code == 204
    patch_connector_grants(client, "team", {
        "connectors": [{"connector_id": connector_id, "permission_status": "enabled"}],
    })
    grants = client.get(connector_grants_path(group_instance_id(client, "team")))
    assert grants.status_code == 200
    assert grants.json()["connectors"] == [connector_id]
    assert grants.json()["direct"] == []
    assert client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish").status_code == 200
    assert client.get(target_url).json() == {"connectors": [], "capabilities": []}


def test_unsupported_edits_retain_definition_and_configuration(client: TestClient) -> None:
    created = client.post("/api/admin/connectors/mcp/personal-oauth", json=payload()).json()["connector"]
    url = f'/api/admin/connectors/mcp/{created["connector_id"]}'
    assert client.patch(url, json={"display_name": "Changed"}).status_code == 422
    assert client.put(f'/api/admin/connectors/downstream_mcp/{created["connector_id"]}/configuration', json={"configuration": {"auth_mode": "none", "endpoint_url": "https://changed.example/mcp"}}).status_code == 422
    assert client.get(f'/api/admin/connectors/inventory/downstream_mcp/{created["connector_id"]}').json() == created
    DeletionReviewHttp(client, "downstream_mcp", created["connector_id"], {}).complete()
    assert client.get(f'/api/admin/connectors/inventory/downstream_mcp/{created["connector_id"]}').status_code == 404
