from collections.abc import Iterator

import pytest

from tests.support.capability_operations import activate
from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.umbod.rest.connectors.portable.admin_http import (
    PortableAdmin,
    configuration_changes,
    actor_headers,
    seeded_portable_admin,
    settings as settings,
)
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.identity.portable import portable_permission_id
from umbod.rest.settings import APISettings


@pytest.fixture
def published_portable(settings: APISettings) -> Iterator[PortableAdmin]:
    with seeded_portable_admin(settings, additional_operation="secondary") as admin:
        client = admin.client
        headers = actor_headers("umbod-admins")
        client.put(admin.url, headers=headers, json=configuration_changes(admin)).raise_for_status()
        client.post(f"{admin.connector_url}/publish", headers=headers).raise_for_status()
        client.patch(admin.tools_url, headers=headers, json={"operations": [
            activate("tool", "probe", "enabled"),
            activate("tool", "secondary", "enabled"),
        ]}).raise_for_status()
        yield admin


def test_portable_tool_grant_exposes_only_the_granted_tool(published_portable: PortableAdmin) -> None:
    client = published_portable.client
    headers = actor_headers("umbod-admins")
    permission_id = portable_permission_id(published_portable.connector_id)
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
        "connector_id": permission_id, "kind": "portable", "ownership": "shared",
        "display_name": "Configuration probe",
        "capability_description": "Provides a probe operation that must remain inactive.",
        "capabilities": [{
            "kind": "tool", "key": "probe", "name": "probe",
            "description": "Detect accidental execution of the inactive connector.",
            "input_schema": {"type": "object", "additionalProperties": False},
            "output_schema": {"status": "absent"},
        }],
    }]
    denied = client.get("/api/me/connectors", headers=actor_headers("ungranted"))
    assert denied.status_code == 200
    assert denied.json()["connectors"] == []


@pytest.mark.parametrize("withdrawal", ["publication", "authentication", "readiness"])
def test_portable_connector_grant_tracks_activation_and_availability(
    published_portable: PortableAdmin, settings: APISettings, withdrawal: str,
) -> None:
    admin = published_portable
    client = admin.client
    headers = actor_headers("umbod-admins")
    reader = actor_headers("readers")
    register_group(client, "readers", headers=headers)
    patch_connector_grants(client, "readers", {"connectors": [{
        "connector_id": portable_permission_id(admin.connector_id), "permission_status": "enabled",
    }]}, headers=headers)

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
        readiness = DatabaseManagedPortableReadinessStore(admin.runtime.database)
        client.portal.call(readiness.begin_configuration_check, admin.connector_id)
    else:
        client.post(f"{admin.connector_url}/unpublish", headers=headers).raise_for_status()
    withdrawn = client.get("/api/me/connectors", headers=reader)
    assert withdrawn.status_code == 200
    assert withdrawn.json()["connectors"] == []
