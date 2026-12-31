from contextlib import AbstractAsyncContextManager
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.support.connector_grant_http import connector_grants_path
from tests.support.connector_permissions import register_group_with_grants
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.filesystem.models import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, CapabilityPermissionRecord
from umbod.core.persistence import (
    Database, InsertCommand, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, ReadSession, TransactionMode,
)
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


_PATH = "/api/admin/permissions/targets/group"
_GROUP = " Téam/a/../+b?& "
_ISSUER = LOCAL_DEVELOPMENT_ISSUER


@pytest.fixture
def grant_api(admin_permission_http: AdminPermissionHttp) -> tuple[TestClient, Database]:
    client, _, factories, _ = admin_permission_http
    return client, factories.persistence_runtime.database


async def _seed_group_grants(database: Database) -> tuple[str, dict[str, dict[str, JsonValue]]]:
    capability = ConnectorCapabilityRef(
        connector_id="stored-connector", capability_kind="resource_template", capability_key="details",
    )
    group = await register_group_with_grants(database, _GROUP, ("stored-connector",), (capability,))
    await register_group_with_grants(database, _GROUP.strip(), ("other-connector",), ())
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "private skill instructions", "review")
    assert await DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY).grant(group, SkillRef(source_id=source.id, name="review")) is True
    node_id = uuid4()
    await DatabaseAccessControl(database).add_grant(AccessGrant(
        node_id=node_id, principal=Principal(type=PrincipalType.GROUP, issuer=_ISSUER, id=group.group_id),
        permissions={Permission.READ}, recursive=False,
    ))
    namespace = await DatabaseNamespaceRegistry(database).create(CreateSharedNamespace(
        name="Shared", description="Private namespace description",
        access_changes=[NamespaceAccessChange(**group.model_dump(), access="read")],
    ), _ISSUER)
    assert isinstance(namespace, SharedNamespaceView)
    return group.instance_id, {
        "connector-grants": {
            "connectors": ["stored-connector"],
            "direct": [{"connector_id": "stored-connector", "capability_kind": "resource_template", "capability_key": "details"}],
        },
        "skill-grants": {
            "can_edit": False, "items": [{
                "name": "review", "source_id": str(source.id), "source_label": "Team skills",
                "description": "Work instructions", "granted": True,
            }],
        },
        "filesystem-grants": {
            "can_edit": False, "namespaces": [{
                "namespace_id": str(namespace.id), "root_node_id": str(namespace.root_node_id), "name": "Shared",
                "description": "Private namespace description", "direct": "read", "revision": namespace.revision,
            }],
            "nodes": [{"resource": {
                "kind": "filesystem_node", "node_id": str(node_id), "issuer": _ISSUER, "scope": "node_only",
            }, "action": "read"}],
        },
        "tool-exposure": {"providers": [], "overrides": []},
    }


def test_group_reads_return_only_the_selected_instance_and_domain(
    grant_api: tuple[TestClient, Database],
) -> None:
    client, database = grant_api
    assert client.portal is not None
    instance, snapshots = client.portal.call(_seed_group_grants, database)
    for domain, snapshot in snapshots.items():
        response = client.get(f"{_PATH}/{instance}/{domain}")
        assert response.status_code == 200
        assert response.json() == {
            "target": {"kind": "group", "target_id": instance}, "group_id": _GROUP, **snapshot,
        }
        assert response.headers["cache-control"] == "no-store"
        assert "Group-Instance" not in response.headers


def test_group_grant_read_does_not_require_csrf_or_register_unknown_group(
    grant_api: tuple[TestClient, Database],
) -> None:
    client, _ = grant_api

    response = client.get(connector_grants_path(uuid4().hex), headers={"Cookie": "session=test"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Permission target not found"}
    assert "Group-Instance" not in response.headers
    assert client.get("/api/admin/groups").json() == {"groups": []}


@pytest.mark.parametrize("storage_failure", [
    PersistenceBusyError("private storage diagnostic"),
    PersistenceOperationError("private storage diagnostic"),
    PersistenceDecodingError("private_table", "private_field", ValueError("private storage diagnostic")),
])
def test_group_grant_reads_sanitize_typed_persistence_failures(
    grant_api: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch, storage_failure: Exception,
) -> None:
    client, database = grant_api

    def fail_read_session() -> AbstractAsyncContextManager[ReadSession]:
        raise storage_failure

    monkeypatch.setattr(database, "read_session", fail_read_session)
    response = client.get(connector_grants_path(uuid4().hex))

    assert response.status_code == 503
    assert response.json() == {"detail": "Grant storage unavailable"}
    assert response.headers["cache-control"] == "no-store"


async def _store_invalid_capability_grant(database: Database) -> str:
    group = await register_skill_group(database, _GROUP)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(
            row=CapabilityPermissionRecord(
                grant_id=uuid4().hex, target_kind="group", target_id=_GROUP, connector_id="stored-connector",
                capability_kind="private-invalid-kind", capability_key="details",
            ),
        ))
    return group.instance_id


def test_group_grant_read_sanitizes_invalid_stored_capability_kind(
    grant_api: tuple[TestClient, Database],
) -> None:
    client, database = grant_api
    assert client.portal is not None
    instance = client.portal.call(_store_invalid_capability_grant, database)

    response = client.get(connector_grants_path(instance))

    assert response.status_code == 503
    assert response.json() == {"detail": "Grant storage unavailable"}
