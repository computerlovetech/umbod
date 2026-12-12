from collections.abc import Iterator
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from re import fullmatch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.administrator.grant_assignments import GrantSelection
from umbod.core.filesystem.models import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceGroupAccess, SharedNamespaceView
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.schema import CAPABILITY_PERMISSION_TABLE, GroupCapabilityPermissionRecord
from umbod.core.persistence import (
    Database, InsertCommand, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, ReadSession, TransactionMode,
)
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings


_PATH = "/api/admin/permissions/group-grants"
_GROUP = " Téam/a/../+b?& "
_ISSUER = "https://identity.example.test"


@pytest.fixture
def grant_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Database]]:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    runtime = create_inmemory_runtime()
    settings = APISettings(
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "disabled", "environment": "development"},
        connector_store={"type": "inmemory"},
    )
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        yield client, runtime.database


def _grant(kind: str, action: str, **resource: str) -> dict[str, JsonValue]:
    return {"resource": {"kind": kind, **resource}, "action": action}


async def _seed_group_grants(database: Database) -> list[dict[str, JsonValue]]:
    group = await register_skill_group(database, _GROUP)
    connector_permissions = await create_group_permission_store(database)
    capability = ConnectorCapabilityRef(
        connector_id="stored-connector", capability_kind="resource_template", capability_key="details",
    )
    await connector_permissions.update_group_permissions(permission_grants(
        group.group_id, ("stored-connector",), (capability,),
    ))
    await connector_permissions.update_group_permissions(permission_grants(
        _GROUP.strip(), ("other-connector",), (),
    ))
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database), source, "private skill instructions", "review")
    assert await DatabaseSkillGrantService(database).grant(group, SkillRef(source_id=source.id, name="review")) is True
    node_id = uuid4()
    await DatabaseAccessControl(database).add_grant(AccessGrant(
        node_id=node_id, principal=Principal(type=PrincipalType.GROUP, issuer=_ISSUER, id=group.group_id),
        permissions={Permission.READ}, recursive=False,
    ))
    namespace = await DatabaseNamespaceRegistry(database).create(CreateSharedNamespace(
        name="Shared", description="Private namespace description",
        groups=[NamespaceGroupAccess(group_id=group.group_id, access="read")],
    ), _ISSUER)
    assert isinstance(namespace, SharedNamespaceView)
    return [
        _grant("connector", "access", connector_id="stored-connector"),
        _grant("connector_capability", "use", connector_id="stored-connector",
               capability_kind="resource_template", capability_key="details"),
        _grant("skill", "use", source_id=str(source.id), name="review"),
        _grant("filesystem_node", "read", node_id=str(node_id), issuer=_ISSUER, scope="node_only"),
        *(_grant("filesystem_namespace", action, namespace_id=str(namespace.id),
                 root_node_id=str(namespace.root_node_id), issuer=_ISSUER, scope="recursive")
          for action in ("discover", "read")),
    ]


@pytest.mark.parametrize("selection", [
    None, "all", "connector", "connector_capability", "skill", "filesystem_node", "filesystem_namespace",
])
def test_group_grant_reads_return_only_selected_assignments_for_exact_id(
    grant_api: tuple[TestClient, Database], selection: GrantSelection | None,
) -> None:
    client, database = grant_api
    assignments = client.portal.call(_seed_group_grants, database)
    query = {"group_id": _GROUP}
    if selection is not None:
        query["resource_kind"] = selection

    response = client.get(_PATH, params=query)

    expected = assignments if selection in {None, "all"} else [
        grant for grant in assignments if isinstance(grant["resource"], dict) and grant["resource"]["kind"] == selection
    ]
    assert response.status_code == 200
    assert response.json() == {"group_id": _GROUP, "resource_kind": selection or "all", "grants": expected}
    assert response.headers["cache-control"] == "no-store"
    assert fullmatch(r"[0-9a-f]{32}", response.headers["Group-Instance"])


@pytest.mark.parametrize("query", [{}, {"group_id": "team", "resource_kind": "invalid"}, {"group_id": "team", "resource_kind": ""}])
def test_group_grant_reads_reject_missing_group_id_and_invalid_selectors(
    grant_api: tuple[TestClient, Database], query: dict[str, str],
) -> None:
    client, _ = grant_api

    response = client.get(_PATH, params=query)

    assert response.status_code == 422


def test_group_grant_read_does_not_require_csrf_or_register_unknown_group(
    grant_api: tuple[TestClient, Database],
) -> None:
    client, _ = grant_api

    response = client.get(_PATH, params={"group_id": "unknown"}, headers={"Cookie": "session=test"})

    assert response.status_code == 200
    assert response.json() == {"group_id": "unknown", "resource_kind": "all", "grants": []}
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
    response = client.get(_PATH, params={"group_id": "team"})

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "storage_unavailable"}}
    assert response.headers["cache-control"] == "no-store"


async def _store_invalid_capability_grant(database: Database) -> None:
    await register_skill_group(database, _GROUP)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(CAPABILITY_PERMISSION_TABLE, InsertCommand(
            row=GroupCapabilityPermissionRecord(
                group_id=_GROUP, connector_id="stored-connector",
                capability_kind="private-invalid-kind", capability_key="details",
            ),
        ))


def test_group_grant_read_sanitizes_invalid_stored_capability_kind(
    grant_api: tuple[TestClient, Database],
) -> None:
    client, database = grant_api
    client.portal.call(_store_invalid_capability_grant, database)

    response = client.get(_PATH, params={"group_id": _GROUP})

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "storage_unavailable"}}


@pytest.mark.parametrize(
    "method,path",
    [
        ("PUT", "/groups/team"),
        ("DELETE", "/groups/team"),
        ("GET", "/permissions/groups"),
        ("POST", "/permissions/groups/team"),
        ("DELETE", "/permissions/groups/team"),
        ("GET", "/permissions/group-permissions?group_id=team"),
        ("PUT", "/permissions/group-permissions?group_id=team"),
        ("PUT", "/permissions/groups/team/permissions"),
        ("GET", "/mcp-permissions/groups"),
        ("POST", "/mcp-permissions/groups/team"),
        ("DELETE", "/mcp-permissions/groups/team"),
        ("GET", "/mcp-permissions/assignable-targets"),
        ("GET", "/mcp-permissions/group-grants?group_id=team"),
        ("PATCH", "/mcp-permissions/group-grants?group_id=team"),
    ],
)
def test_retired_group_and_permission_routes_are_not_available(
    grant_api: tuple[TestClient, Database], method: str, path: str,
) -> None:
    client, _ = grant_api

    response = client.request(method, f"/api/admin{path}", follow_redirects=False)

    assert response.status_code == 404
