from dataclasses import dataclass
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.core.permissions.connector_grants.service_target import NonLoginAdapter
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, DEFAULT_IDENTITIES, IdentityRegistration, IdentityRegistrations
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import Database
from umbod.core.skills import SkillRef
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.rest.mcp_permissions.dependencies import get_target_registry

_TARGETS = "/api/admin/permissions/targets"


@dataclass(frozen=True)
class _Recipient:
    client: TestClient
    database: Database
    target: GrantTarget
    groups: tuple[GroupInstance, ...]

    @property
    def path(self) -> str:
        return f"{_TARGETS}/{self.target.kind}/{self.target.target_id}"


@pytest.fixture
def recipient(admin_permission_http: AdminPermissionHttp) -> _Recipient:
    client, admin, factories, _ = admin_permission_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    adapter = NonLoginAdapter()
    identities = IdentityRegistrations((*DEFAULT_IDENTITIES.entries, IdentityRegistration(adapter.registration(), None)))
    admin.dependency_overrides[get_target_registry] = lambda: identities.registry
    groups = tuple(client.portal.call(register_skill_group, database, name) for name in ("desk", "support"))
    target = client.portal.call(adapter.create, database, uuid4().hex, groups)
    return _Recipient(client, database, target, groups)


def test_ungated_recipient_rejects_disabling_or_forging_sources_and_retains_inherited_access(
    recipient: _Recipient,
) -> None:
    client = recipient.client
    assert client.portal is not None
    namespace = client.portal.call(
        DatabaseNamespaceRegistry(recipient.database).create,
        CreateSharedNamespace(name="Shared", access_changes=[
            NamespaceAccessChange(**group.model_dump(), access="read") for group in recipient.groups
        ]), LOCAL_DEVELOPMENT_ISSUER,
    )
    assert isinstance(namespace, SharedNamespaceView)
    policy = next(item for item in client.get(_TARGETS).json()["targets"] if item["kind"] == recipient.target.kind)
    assert policy == {
        "kind": recipient.target.kind, "administration": "replacement",
        "domains": [
            {"domain": "filesystem", "requires_opt_in": False},
            {"domain": "skills", "requires_opt_in": True},
        ],
    }
    path = f"{recipient.path}/filesystem-grants"
    initial = client.get(path).json()
    assert initial["enabled"] is True and initial["requires_opt_in"] is False
    assert initial["node_share_control"] is True
    body = {
        "enabled": True, "expected_etag": initial["etag"], "node_shares_enabled": True,
        "direct": [{"namespace_id": str(namespace.id), "access": "read_write"}],
    }
    for change in ({"enabled": False}, {"inherited": []}):
        invalid = client.put(path, json={**body, **change})
        assert invalid.status_code == 422
        assert invalid.json() == {"detail": "Invalid permission grant"}
    unsupported = client.put(f"{recipient.path}/connector-grants", json={"expected_revision": 0, "direct": []})
    assert unsupported.status_code == 404
    assert unsupported.json() == {"detail": "Permission target not found"}
    assert client.get(path).json() == initial
    saved = client.put(path, json=body)
    assert saved.status_code == 200
    assert saved.json()["node_shares_enabled"] is True
    row, = saved.json()["namespaces"]
    assert row["direct"] == row["effective"] == "read_write"
    assert row["inherited"] == [{**group.model_dump(), "access": "read"} for group in recipient.groups]
    cleared = client.put(path, json={**body, "expected_etag": saved.json()["etag"], "direct": []})
    assert cleared.status_code == 200
    assert cleared.json()["namespaces"] == [{**row, "direct": "none", "effective": "read"}]


def test_skill_replacement_removes_only_the_direct_source(recipient: _Recipient) -> None:
    client, database = recipient.client, recipient.database
    assert client.portal is not None
    call = client.portal.call
    source = call(configure_skill_source, database)
    call(publish_skills, DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "approved", "triage")
    ref = SkillRef(source_id=source.id, name="triage")
    for group in recipient.groups:
        call(DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant, group, ref)
    path = f"{recipient.path}/skill-grants"
    initial = client.get(path).json()
    assert initial["requires_opt_in"] is True and initial["enabled"] is False
    skill = ref.model_dump(mode="json")
    wrong_method = client.patch(path, json={
        "operation": "grant", "resource": {"kind": "skill", **skill}, "action": "use",
    })
    assert wrong_method.status_code == 404
    assert wrong_method.json() == {"detail": "Permission target not found"}
    assert client.get(path).json() == initial
    saved = client.put(path, json={"expected_etag": initial["etag"], "enabled": True, "direct": [skill]})
    assert saved.status_code == 200
    assert saved.json()["direct"] == saved.json()["effective"] == [skill]
    assert saved.json()["inherited"] == [{**group.model_dump(), "skills": [skill]} for group in recipient.groups]
    cleared = client.put(path, json={"expected_etag": saved.json()["etag"], "enabled": True, "direct": []})
    assert cleared.status_code == 200
    assert cleared.json()["direct"] == []
    assert cleared.json()["effective"] == [skill]
    assert cleared.json()["inherited"] == saved.json()["inherited"]


def test_recreated_group_invalidates_outstanding_recipient_edit(recipient: _Recipient) -> None:
    client = recipient.client
    assert client.portal is not None
    path = f"{recipient.path}/skill-grants"
    etag = client.get(path).json()["etag"]
    group = recipient.groups[0]
    client.portal.call(delete_group, recipient.database, group.group_id)
    replacement = client.portal.call(register_skill_group, recipient.database, group.group_id)
    assert replacement.instance_id != group.instance_id
    saved = client.put(path, json={"expected_etag": etag, "enabled": True, "direct": []})
    for response in (saved, client.get(path)):
        assert response.status_code == 409
        assert response.json() == {"detail": "Reload permissions and repair any stale memberships before retrying"}
