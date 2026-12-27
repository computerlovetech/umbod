from uuid import uuid4

import pytest

from tests.umbod.rest.connectors.portable.admin_http import (
    PortableAdmin,
    actor_headers,
    seeded_portable_admin,
    portable_admin as portable_admin,
    settings as settings,
)
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    SetCapabilityDescriptionOverride,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging import DatabaseEventStream
from umbod.rest.settings import APISettings

PORTABLE_BASE = "/api/admin/connectors/portable"


def test_inactive_portable_uses_shared_revisioned_override_and_rejects_stale_writes(
    portable_admin: PortableAdmin,
) -> None:
    client = portable_admin.client
    namespace = str(portable_admin.connector_id)
    url = f"{PORTABLE_BASE}/{namespace}/capabilities?include=description"
    headers = actor_headers("umbod-admins")
    base = client.get(url, headers=headers)
    assert base.status_code == 200
    assert base.headers["cache-control"] == "no-store"
    base_body = base.json()
    assert set(base_body) == {"connector_kind", "connector_id", "description"}
    assert base_body["connector_kind"] == "portable"
    assert base_body["connector_id"] == namespace
    assert base_body["description"] == {
        "connector_kind": "portable",
        "connector_id": namespace,
        "base_description": "Provides a probe operation that must remain inactive.",
        "effective_description": "Provides a probe operation that must remain inactive.",
        "override": {"state": "system", "revision": 0},
    }

    saved = client.patch(url, headers=headers, json={"operations": [{
        "operation": "set_capability_description", "description": "Curated greeting", "expected_revision": 0,
    }]})
    assert saved.status_code == 200
    assert saved.json()["description"] == {
        **base_body["description"], "effective_description": "Curated greeting",
        "override": {"state": "overridden", "description": "Curated greeting", "revision": 1},
    }
    for command in ({"operation": "set_capability_description", "description": "Stale greeting"}, {"operation": "use_system_capability_description"}):
        conflict = client.patch(url, headers=headers, json={"operations": [{**command, "expected_revision": 0}]})
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": {
            "code": "capability_description_revision_conflict", "current": saved.json()["description"],
        }}

    reset = client.patch(url, headers=headers, json={"operations": [{"operation": "use_system_capability_description", "expected_revision": 1}]})
    assert reset.status_code == 200
    assert reset.json()["description"] == {**base_body["description"], "override": {"state": "system", "revision": 2}}
    assert client.get(url, headers=headers).json() == reset.json()

    assert client.portal is not None
    events = client.portal.call(
        DatabaseEventStream(portable_admin.runtime.database).list_after_types, 0, 20,
        ("connector.capability_description_override.changed",),
    )
    assert [event.event.metadata for event in events] == [
        {"connector_kind": "portable", "connector_id": portable_permission_id(portable_admin.connector_id),
         "action": action, "revision": str(revision)}
        for action, revision in (("set", 1), ("clear", 2))
    ]


@pytest.mark.parametrize(("group", "status"), [("umbod-users", 403), ("", 401)])
def test_portable_override_requires_administrator(
    portable_admin: PortableAdmin, group: str, status: int,
) -> None:
    client = portable_admin.client
    url = f"{PORTABLE_BASE}/{portable_admin.connector_id}/capabilities?include=description"
    headers = actor_headers(group) if group else {}
    assert client.get(url, headers=headers).status_code == status
    assert client.patch(url, headers=headers, json={"operations": [{
        "operation": "set_capability_description", "description": "Rejected", "expected_revision": 0,
    }]}).status_code == status


def test_portable_override_remains_closed_when_admin_authentication_is_disabled(settings: APISettings) -> None:
    settings.admin_authentication.mode = "disabled"
    with seeded_portable_admin(settings) as admin:
        url = f"{PORTABLE_BASE}/{admin.connector_id}/capabilities?include=description"
        headers = actor_headers("umbod-admins")
        assert admin.client.get(url, headers=headers).status_code == 401
        assert admin.client.patch(url, headers=headers, json={"operations": [{
            "operation": "set_capability_description", "description": "Rejected", "expected_revision": 0,
        }]}).status_code == 401


@pytest.mark.parametrize("description", ["  ", "Not\x85plain", "x" * 301])
def test_portable_override_reuses_the_shared_description_boundary(
    portable_admin: PortableAdmin, description: str,
) -> None:
    client = portable_admin.client
    url = f"{PORTABLE_BASE}/{portable_admin.connector_id}/capabilities?include=description"
    headers = actor_headers("umbod-admins")
    rejected = client.patch(url, headers=headers, json={"operations": [{
        "operation": "set_capability_description", "description": description, "expected_revision": 0,
    }]})
    assert rejected.status_code == 422
    assert client.get(url, headers=headers).json()["description"]["override"] == {"state": "system", "revision": 0}


def test_portable_override_only_targets_canonical_managed_identity(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    headers = actor_headers("umbod-admins")
    for target in (
        uuid4(), portable_admin.private_revision.draft_id, portable_admin.private_revision.revision_id,
        portable_admin.connector_id.hex, portable_permission_id(portable_admin.connector_id), "malformed",
    ):
        url = f"{PORTABLE_BASE}/{target}/capabilities?include=description"
        assert client.get(url, headers=headers).status_code == 404
        assert client.patch(url, headers=headers, json={"operations": [{
            "operation": "set_capability_description", "description": "Rejected", "expected_revision": 0,
        }]}).status_code == 404


def test_portable_override_does_not_share_the_native_bare_identifier(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    assert client.portal is not None
    managed_id = str(portable_admin.connector_id)
    key = ConnectorCapabilityDescriptionKey(kind="native", connector_id=managed_id)
    factory = ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(portable_admin.runtime.database)
    store = client.portal.call(factory.create)
    native = client.portal.call(store.set, SetCapabilityDescriptionOverride(
        key=key, description="Native override", expected_revision=0,
    ))

    portable = client.patch(f"{PORTABLE_BASE}/{managed_id}/capabilities?include=description", headers=actor_headers("umbod-admins"), json={"operations": [{
        "operation": "set_capability_description", "description": "Portable override", "expected_revision": 0,
    }]})
    assert portable.status_code == 200
    assert portable.json()["description"]["effective_description"] == "Portable override"
    assert client.portal.call(store.get, key) == native
