from collections.abc import Iterator

import pytest

from tests.support.capability_operations import activate
from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.support.sdk_configuration import begin_saved_check, save_settings
from tests.umbod.rest.connectors.sdk.admin_http import (
    SdkAdmin,
    VALID_CONFIGURATION,
    actor_headers,
    sdk_admin_client,
    seeded_sdk_admin,
    settings as settings,
)
from tests.umbod.rest.user_catalogue.managed_inventory import publish_managed_inventory
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, GroupConnectorPermissionRecord
from umbod.core.persistence import Database, InsertCommand, TransactionMode
from umbod.rest.settings import APISettings


@pytest.fixture
def published_sdk(settings: APISettings) -> Iterator[SdkAdmin]:
    with seeded_sdk_admin(settings, additional_operation="secondary") as admin:
        client = admin.client
        headers = actor_headers("umbod-admins")
        assert client.portal is not None
        client.portal.call(save_settings, admin.runtime.database, admin.connector_id, VALID_CONFIGURATION)
        client.post(f"{admin.connector_url}/publish", headers=headers).raise_for_status()
        client.patch(admin.tools_url, headers=headers, json={"operations": [
            activate("tool", "probe", "enabled"),
            activate("tool", "secondary", "enabled"),
        ]}).raise_for_status()
        yield admin


def test_sdk_tool_grant_exposes_only_the_granted_tool(published_sdk: SdkAdmin) -> None:
    client = published_sdk.client
    headers = actor_headers("umbod-admins")
    permission_id = sdk_permission_id(published_sdk.connector_id)
    register_group(client, "readers", headers=headers)
    patch_connector_grants(client, "readers", {"capabilities": [{
        "connector_id": permission_id, "capability_kind": "tool", "capability_key": "probe",
        "permission_status": "enabled",
    }]}, headers=headers)

    response = client.get("/api/me/connectors", headers=actor_headers("readers"))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"identity_key", "personal_enabled", "connectors"}
    assert len(body["identity_key"]) == 64
    assert body["connectors"] == [{
        "connector_id": permission_id, "kind": "sdk", "ownership": "shared",
        "display_name": "Configuration probe",
        "capability_description": "Provides a probe operation that must remain inactive.",
        "capabilities": [{
            "kind": "tool", "key": "probe", "name": "Probe",
            "description": "Detect accidental execution of the inactive connector.",
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": {"status": "absent"},
        }],
    }]
    denied = client.get("/api/me/connectors", headers=actor_headers("ungranted"))
    assert denied.status_code == 200
    assert denied.json()["connectors"] == []


def test_explicit_grant_exposes_only_public_tool_schema_until_unpublication(settings: APISettings) -> None:
    with sdk_admin_client(settings) as (client, runtime):
        admin = actor_headers("umbod-admins")
        reader = actor_headers("readers")
        assert client.get("/api/me/connectors", headers=reader).raise_for_status().json()["connectors"] == []
        assert client.portal is not None
        identity = client.portal.call(publish_managed_inventory, runtime.database, False)
        assert client.get("/api/me/connectors", headers=reader).raise_for_status().json()["connectors"] == []
        register_group(client, "readers", headers=admin)
        patch_connector_grants(client, "readers", {"capabilities": [{
            "connector_id": identity, "capability_kind": "tool", "capability_key": "greet",
            "permission_status": "enabled",
        }]}, headers=admin)
        response = client.get("/api/me/connectors", headers=reader).raise_for_status()
        connector, = response.json()["connectors"]
        assert connector["connector_id"] == identity
        assert connector["kind"] == "sdk"
        assert connector["ownership"] == "shared"
        assert "workspace" not in response.text
        assert "unchanged" not in response.text
        tool, = connector["capabilities"]
        assert set(tool) == {"kind", "key", "name", "description", "input_schema", "output_schema"}
        assert (tool["kind"], tool["key"]) == ("tool", "greet")
        assert tool["input_schema"]["properties"] == {"message": {"type": "string"}}
        assert tool["input_schema"]["required"] == ["message"]
        assert tool["output_schema"] == {"status": "absent"}
        connector_id = managed_id_from_permission_id(identity)
        client.post(f"/api/admin/connectors/sdk/{connector_id}/unpublish", headers=admin).raise_for_status()
        assert client.get("/api/me/connectors", headers=reader).raise_for_status().json()["connectors"] == []


def test_stored_managed_wildcard_does_not_expose_tools(published_sdk: SdkAdmin) -> None:
    client = published_sdk.client
    register_group(client, "readers", headers=actor_headers("umbod-admins"))

    async def seed_legacy_grant(database: Database) -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
                group_id="readers", connector_id=sdk_permission_id(published_sdk.connector_id),
            )))

    assert client.portal is not None
    client.portal.call(seed_legacy_grant, published_sdk.runtime.database)

    response = client.get("/api/me/connectors", headers=actor_headers("readers"))
    assert response.status_code == 200
    assert response.json()["connectors"] == []


@pytest.mark.parametrize("withdrawal", ["publication", "authentication", "readiness"])
def test_individual_sdk_grants_track_activation_and_availability(
    published_sdk: SdkAdmin, settings: APISettings, withdrawal: str,
) -> None:
    admin = published_sdk
    client = admin.client
    headers = actor_headers("umbod-admins")
    reader = actor_headers("readers")
    register_group(client, "readers", headers=headers)
    patch_connector_grants(client, "readers", {"capabilities": [{
        "connector_id": sdk_permission_id(admin.connector_id), "permission_status": "enabled",
        "capability_kind": "tool", "capability_key": key,
    } for key in ("probe", "secondary")]}, headers=headers)

    visible = client.get("/api/me/connectors", headers=reader)
    assert visible.status_code == 200
    connector, = visible.json()["connectors"]
    assert {tool["key"] for tool in connector["capabilities"]} == {"probe", "secondary"}

    client.patch(admin.tools_url, headers=headers, json={"operations": [
        activate("tool", "probe", "disabled"),
    ]}).raise_for_status()
    remaining = client.get("/api/me/connectors", headers=reader)
    assert remaining.status_code == 200
    connector, = remaining.json()["connectors"]
    assert [tool["key"] for tool in connector["capabilities"]] == ["secondary"]

    if withdrawal == "authentication":
        settings.mcp.auth_mode = "none"
    elif withdrawal == "readiness":
        client.portal.call(begin_saved_check, admin.runtime.database, admin.connector_id)
    else:
        client.post(f"{admin.connector_url}/unpublish", headers=headers).raise_for_status()
    withdrawn = client.get("/api/me/connectors", headers=reader)
    assert withdrawn.status_code == 200
    assert withdrawn.json()["connectors"] == []
