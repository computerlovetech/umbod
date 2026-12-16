import pytest
from fastapi import FastAPI
from starlette.routing import Mount

from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.user_catalogue.dependencies import get_personal_catalogue_store_supplier

from tests.support.capability_operations import activate
from tests.support.connector_grant_http import patch_connector_grants, register_group
from umbod.core.connectors.downstream_mcp.models import DiscoveredServerIcon
from tests.umbod.rest.connectors.downstream_mcp.test_routes_acceptance import (
    _downstream_client_with_tool, connector_availability as connector_availability,
)


class ForbiddenPersonalCatalogueStoreSupplier:
    async def create(self) -> DownstreamMcpStores:
        raise AssertionError("Personal dependencies must remain unresolved")


@pytest.mark.parametrize(("icon_src", "expected_icon"), [
    ("", {}),
    ("https://icons.example.test/logo.png", {"icon_url": "https://icons.example.test/logo.png"}),
    ("data:image/png;base64,aWNvbg==", {"icon_url": "data:image/png;base64,aWNvbg=="}),
    ("https://user:secret@icons.example.test/logo.png", {}),
    ("file:///tmp/logo.png", {}),
])
def test_shared_downstream_catalogue_uses_explicit_grants_and_current_activation(
    icon_src: str, expected_icon: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    icons = (
        DiscoveredServerIcon(src=icon_src),
        DiscoveredServerIcon(src="https://icons.example.test/alternate.png"),
    ) if icon_src else ()
    client, connector_id = _downstream_client_with_tool(icons)
    assert isinstance(client.app, FastAPI)
    app = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/me")
    monkeypatch.setitem(app.dependency_overrides, get_personal_catalogue_store_supplier, ForbiddenPersonalCatalogueStoreSupplier)
    with client:
        url = f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}"
        client.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish").raise_for_status()
        client.patch(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools", json={"operations": [activate("tool", "echo", "enabled")]}).raise_for_status()
        register_group(client, "umbod-admins")
        patch_connector_grants(client, "umbod-admins", {"connectors": [{
            "connector_id": connector_id, "permission_status": "enabled",
        }]})
        assert client.get("/api/me/connectors").json()["connectors"] == []
        patch_connector_grants(client, "umbod-admins", {"capabilities": [{
            "connector_id": connector_id, "capability_kind": "tool", "capability_key": "echo",
            "permission_status": "enabled",
        }]})
        response = client.get("/api/me/connectors")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["personal_enabled"] is False
        assert client.get("/api/me/connectors/mcp").status_code == 404
        if expected_icon:
            assert client.get(url).json()["icon_url"] == expected_icon["icon_url"]
        assert response.json()["connectors"] == [{
            "connector_id": connector_id, "kind": "downstream_mcp",
            "display_name": "Alpha", "capability_description": "Manage downstream tools",
            "ownership": "shared", "capabilities": [{
                "kind": "tool", "key": "echo", "name": "Echo", "description": "Echo",
                "input_schema": {"type": "object"}, "output_schema": {"status": "absent"},
            }],
            **expected_icon,
        }]
        client.patch(f"/api/admin/connectors/downstream_mcp/{connector_id}/capabilities?include=tools", json={"operations": [activate("tool", "echo", "disabled")]}).raise_for_status()
        assert client.get("/api/me/connectors").json()["connectors"] == []
