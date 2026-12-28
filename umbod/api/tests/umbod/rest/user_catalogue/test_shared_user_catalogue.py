import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Mount

from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.user_catalogue.dependencies import get_personal_catalogue_store_supplier

from tests.support.capability_operations import activate
from tests.support.connector_grant_http import patch_connector_grants, register_group
from umbod.core.connectors.downstream_mcp.models import DiscoveredServerIcon
from tests.umbod.rest.connectors.downstream_mcp.connector_http import (
    downstream_client_with_tool,
)


class ForbiddenPersonalCatalogueStoreSupplier:
    async def create(self) -> DownstreamMcpStores:
        raise AssertionError("Personal dependencies must remain unresolved")


def _publish_echo(client: TestClient, connector_id: str) -> None:
    client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").raise_for_status()
    client.patch(
        f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools",
        json={"operations": [activate("tool", "echo", "enabled")]},
    ).raise_for_status()
    register_group(client, "umbod-admins")


def _grant_echo(client: TestClient, connector_id: str) -> None:
    patch_connector_grants(client, "umbod-admins", {"capabilities": [{
        "connector_id": connector_id, "capability_kind": "tool", "capability_key": "echo",
        "permission_status": "enabled",
    }]})


def test_shared_downstream_catalogue_uses_explicit_grants_and_current_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    icon_url = "https://icons.example.test/logo.png"
    client, connector_id = downstream_client_with_tool((DiscoveredServerIcon(src=icon_url),))
    assert isinstance(client.app, FastAPI)
    app = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/me")
    monkeypatch.setitem(app.dependency_overrides, get_personal_catalogue_store_supplier, ForbiddenPersonalCatalogueStoreSupplier)
    with client:
        url = f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}"
        _publish_echo(client, connector_id)
        patch_connector_grants(client, "umbod-admins", {"connectors": [{
            "connector_id": connector_id, "permission_status": "enabled",
        }]})
        assert client.get("/api/me/connectors").json()["connectors"] == []
        _grant_echo(client, connector_id)
        response = client.get("/api/me/connectors")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["personal_enabled"] is False
        assert client.get("/api/me/connectors/mcp").status_code == 404
        assert client.get(url).json()["icon_url"] == icon_url
        assert response.json()["connectors"] == [{
            "connector_id": connector_id, "kind": "downstream_mcp",
            "display_name": "Alpha", "capability_description": "Manage downstream tools",
            "ownership": "shared", "capabilities": [{
                "kind": "tool", "key": "echo", "name": "Echo", "description": "Echo",
                "input_schema": {"type": "object"}, "output_schema": {"status": "absent"},
            }],
            "icon_url": icon_url,
        }]
        client.patch(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools", json={"operations": [activate("tool", "echo", "disabled")]}).raise_for_status()
        assert client.get("/api/me/connectors").json()["connectors"] == []


def test_shared_downstream_catalogue_omits_unsafe_icon() -> None:
    icon = DiscoveredServerIcon(src="https://user:secret@icons.example.test/logo.png")
    client, connector_id = downstream_client_with_tool((icon,))
    with client:
        _publish_echo(client, connector_id)
        _grant_echo(client, connector_id)
        response = client.get("/api/me/connectors")
        assert response.status_code == 200
        connector, = response.json()["connectors"]
        assert connector["connector_id"] == connector_id
        assert "icon_url" not in connector
        assert "secret" not in response.text
