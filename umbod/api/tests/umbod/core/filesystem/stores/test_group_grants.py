from uuid import uuid4

import pytest

from tests.support.groups import delete_group
from umbod.core.group_grants import AgentGrantTarget, GroupGrantTarget
from umbod.core.groups import GroupDeleted
from umbod.core.filesystem.group_grants import (
    FilesystemNamespaceGroupGrant,
    FilesystemNamespaceResource,
    FilesystemNodeGroupGrant,
    FilesystemNodeResource,
)
from umbod.core.filesystem.models import (
    AccessGrant,
    Ownership,
    Permission,
    Principal,
    PrincipalType,
)
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    NamespaceAccessChange,
    SharedNamespaceView,
)
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.stores.group_grants import (
    bound_filesystem_namespace_grant_reader,
    bound_filesystem_node_grant_reader,
)
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.groups.models import GroupInstanceId, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import (
    bind_registered_group_read,
    read_group_instance,
)
from umbod.core.persistence import Database, PersistenceRuntime


async def _instance_id(database: Database, group_id: str) -> GroupInstanceId:
    async with database.read_session() as session:
        group = await read_group_instance(session, group_id)
    assert group is not None
    return group.instance_id


@pytest.mark.asyncio
async def test_node_assignments_preserve_issuer_recursion_and_exact_permissions(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    access = DatabaseAccessControl(database)
    node_id = uuid4()
    target_group = "tëam"
    for identifier in (target_group, "te\u0308am"):
        await create_group_management(database).register_group(RegisterGroup(group_id=identifier))
    for principal_type, issuer, group_id, recursive, permissions in (
        (
            PrincipalType.GROUP,
            "first",
            target_group,
            False,
            {Permission.SHARE, Permission.READ},
        ),
        (PrincipalType.GROUP, "second", target_group, True, {Permission.DISCOVER}),
        (PrincipalType.GROUP, "third", target_group, True, set()),
        (PrincipalType.GROUP, "first", "te\u0308am", False, {Permission.DELETE}),
        (PrincipalType.USER, "first", target_group, True, {Permission.WRITE}),
    ):
        await access.add_grant(
            AccessGrant(
                node_id=node_id,
                principal=Principal(type=principal_type, issuer=issuer, id=group_id),
                permissions=permissions,
                recursive=recursive,
            )
        )
    await access.set_owner(
        Ownership(
            node_id=uuid4(),
            owner=Principal(type=PrincipalType.GROUP, issuer="first", id=target_group),
        )
    )
    async with database.read_session() as session:
        group_read = await bind_registered_group_read(session, target_group)
        assert group_read is not None
        target = GroupGrantTarget(
            kind="group", instance_id=group_read.group.instance_id
        )
        grants = await bound_filesystem_node_grant_reader(group_read).list_for_target(
            target
        )

    first = FilesystemNodeResource(
        kind="filesystem_node",
        node_id=node_id,
        issuer="first",
        scope="node_only",
    )
    second = FilesystemNodeResource(
        kind="filesystem_node",
        node_id=node_id,
        issuer="second",
        scope="recursive",
    )
    assert grants == (
        FilesystemNodeGroupGrant(target=target, resource=first, action="read"),
        FilesystemNodeGroupGrant(target=target, resource=first, action="share"),
        FilesystemNodeGroupGrant(target=target, resource=second, action="discover"),
    )


@pytest.mark.asyncio
async def test_namespace_assignments_preserve_access_modes_and_issuer(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    await create_group_management(database).register_group(
        RegisterGroup(group_id="team")
    )
    target = GroupGrantTarget(
        kind="group", instance_id=await _instance_id(database, "team")
    )
    registry = DatabaseNamespaceRegistry(database)
    expected: list[FilesystemNamespaceGroupGrant] = []
    for assignment, permissions in (
        (NamespaceAccessChange(group_id="team", instance_id=target.target_id, access="read"), ("discover", "read")),
        (
            NamespaceAccessChange(group_id="team", instance_id=target.target_id, access="read_write"),
            ("delete", "discover", "read", "write"),
        ),
    ):
        issuer = assignment.access
        view = await registry.create(
            CreateSharedNamespace(
                name=issuer,
                description="",
                access_changes=[assignment],
            ),
            issuer,
        )
        assert isinstance(view, SharedNamespaceView)
        resource = FilesystemNamespaceResource(
            kind="filesystem_namespace",
            namespace_id=view.id,
            root_node_id=view.root_node_id,
            issuer=issuer,
            scope="recursive",
        )
        expected.extend(
            FilesystemNamespaceGroupGrant(
                target=target, resource=resource, action=permission
            )
            for permission in permissions
        )
        await DatabaseAccessControl(database).add_grant(
            AccessGrant(
                node_id=view.root_node_id,
                principal=Principal(type=PrincipalType.GROUP, issuer=issuer, id="team"),
                permissions={Permission.SHARE},
                recursive=True,
            )
        )

    async with database.read_session() as session:
        group_read = await bind_registered_group_read(session, "team")
        assert group_read is not None
        grants = await bound_filesystem_namespace_grant_reader(
            group_read
        ).list_for_target(target)

    assert grants == tuple(
        sorted(expected, key=lambda grant: (grant.resource.namespace_id, grant.action))
    )


@pytest.mark.asyncio
async def test_retired_instance_cannot_read_assignments_for_recreated_group(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    groups = create_group_management(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    retired_id = await _instance_id(database, "team")
    assert await delete_group(database, "team") == GroupDeleted()
    await groups.register_group(RegisterGroup(group_id="team"))
    await DatabaseAccessControl(database).add_grant(
        AccessGrant(
            node_id=uuid4(),
            principal=Principal(type=PrincipalType.GROUP, issuer="issuer", id="team"),
            permissions={Permission.READ},
            recursive=False,
        )
    )

    await DatabaseNamespaceRegistry(database).create(
        CreateSharedNamespace(
            name="Shared",
            description="",
            access_changes=[NamespaceAccessChange(group_id="team", instance_id=await _instance_id(database, "team"), access="read")],
        ),
        "issuer",
    )

    async with database.read_session() as session:
        group_read = await bind_registered_group_read(session, "team")
        assert group_read is not None
        current_id = group_read.group.instance_id
        current = GroupGrantTarget(kind="group", instance_id=current_id)
        retired = GroupGrantTarget(kind="group", instance_id=retired_id)
        assert current != retired
        node_reader = bound_filesystem_node_grant_reader(group_read)
        namespace_reader = bound_filesystem_namespace_grant_reader(group_read)
        agent = AgentGrantTarget(kind="agent", agent_id=current_id)
        assert await node_reader.list_for_target(agent) == ()
        assert await namespace_reader.list_for_target(agent) == ()
        assert await node_reader.list_for_target(retired) == ()
        assert await namespace_reader.list_for_target(retired) == ()
        assert await node_reader.list_for_target(current)
        assert await namespace_reader.list_for_target(current)
