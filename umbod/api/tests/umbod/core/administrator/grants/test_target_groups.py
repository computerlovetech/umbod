from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorPermissionPatch, ConnectorPermissionUpdate
from tests.support.groups import delete_group
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.administrator.grants.target_groups import GroupTargetService
from umbod.core.filesystem.models import AccessGrant, Permission, Principal, PrincipalType
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceAccessChange, SharedNamespaceView
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetNotFound, GrantTargetRegistry
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore


pytestmark = pytest.mark.asyncio
_ADMIN = AdministratorPrincipal(memberships=("ops",))
_ACCESS = AdministratorAccess("ops")


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def service(database: Database) -> GroupTargetService:
    return GroupTargetService(database, _ACCESS, "issuer", registry=DEFAULT_TARGET_REGISTRY)


async def test_connector_read_rejects_retired_id_even_when_it_is_another_group_name(
    database: Database, service: GroupTargetService,
) -> None:
    group = await register_skill_group(database, "A / B+C")
    await delete_group(database, group.group_id)
    await register_skill_group(database, group.instance_id)
    replacement = await register_skill_group(database, group.group_id)
    operation = ConnectorCapabilityRef(connector_id="workspace", capability_kind="tool", capability_key="build")
    await patch_group_permissions(database, replacement, ConnectorPermissionPatch(
        connectors=(ConnectorPermissionUpdate("workspace", "enabled"),),
        capabilities=(CapabilityPermissionUpdate(operation, "enabled"),),
    ))
    with pytest.raises(GrantTargetNotFound):
        await service.connectors(_ADMIN, GrantTarget(kind="group", target_id=group.instance_id))
    current = await service.connectors(_ADMIN, GrantTarget(kind="group", target_id=replacement.instance_id))
    assert current.group == replacement
    assert current.connectors == ("workspace",)
    assert current.direct == (operation,)


async def test_scoped_registry_limits_group_domains_after_access_check(database: Database) -> None:
    group = await register_skill_group(database, "team")
    target = GrantTarget(kind="group", target_id=group.instance_id)
    registration = DEFAULT_TARGET_REGISTRY.adapter(target)
    policy = replace(registration.policy, domains=frozenset({"skills"}))
    registry = GrantTargetRegistry((replace(registration, policy=policy),))
    service = GroupTargetService(database, _ACCESS, "issuer", registry=registry)
    with pytest.raises(AdministratorAccessDenied):
        await service.resolve(AdministratorPrincipal(memberships=()), target, "connectors")
    with pytest.raises(GrantTargetNotFound):
        await service.connectors(_ADMIN, target)
    assert await service.resolve(_ADMIN, target, "skills") == group


async def test_skill_flags_and_instance_are_read_in_one_session(
    database: Database, service: GroupTargetService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = await register_skill_group(database, "team")
    source = await configure_skill_source(database)
    snapshots = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(snapshots, source, "live", "review", "triage")
    grants = DatabaseSkillGrantService(database, registry=DEFAULT_TARGET_REGISTRY)
    await grants.grant(group, SkillRef(source_id=source.id, name="triage"))
    sessions = Mock(wraps=database.read_session)
    monkeypatch.setattr(database, "read_session", sessions)
    catalogue = await service.skills(_ADMIN, GrantTarget(kind="group", target_id=group.instance_id))
    sessions.assert_called_once_with()
    assert catalogue.group_instance_id == group.instance_id
    assert [(item.name, item.granted) for item in catalogue.items] == [("review", False), ("triage", True)]


async def test_filesystem_projects_managed_namespaces_and_only_explicit_group_nodes(
    database: Database, service: GroupTargetService,
) -> None:
    group = await register_skill_group(database, "team")
    other = await register_skill_group(database, "other")
    namespaces = DatabaseNamespaceRegistry(database)
    assignment = NamespaceAccessChange(**other.model_dump(), access="read_write")
    shared = await namespaces.create(CreateSharedNamespace(
        name="shared", description="notes",
        access_changes=[assignment, NamespaceAccessChange(**group.model_dump(), access="read")],
    ), "issuer")
    assert isinstance(shared, SharedNamespaceView)
    await namespaces.create(CreateSharedNamespace(name="unassigned", access_changes=[assignment]), "issuer")
    await namespaces.create(CreateSharedNamespace(name="foreign"), "another issuer")
    node_id = uuid4()
    for recipient in (group, other):
        await DatabaseAccessControl(database).add_grant(AccessGrant(
            node_id=node_id, principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id=recipient.group_id),
            permissions={Permission.READ if recipient == group else Permission.WRITE}, recursive=True,
        ))
    result = await service.filesystem(_ADMIN, GrantTarget(kind="group", target_id=group.instance_id))
    assert [(row.name, row.direct) for row in result.namespaces] == [("shared", "read"), ("unassigned", "none")]
    row = result.namespaces[0]
    assert (row.namespace_id, row.root_node_id, row.description, row.revision) == (
        shared.id, shared.root_node_id, shared.description, shared.revision,
    )
    node, = result.nodes
    assert (node.resource.node_id, node.resource.scope, node.action) == (node_id, "recursive", "read")
