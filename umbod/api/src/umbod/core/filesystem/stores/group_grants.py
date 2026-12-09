from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from typing import cast

from umbod.core.group_grants import GrantResource, GroupGrant, GroupGrantReader
from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.groups.stores.reads import RegisteredGroupRead, bind_registered_group_read, read_group_by_instance_id
from umbod.core.persistence import (
    AllFields,
    AllOf,
    Equals,
    Query,
    ReadSession,
    Unordered,
)

from ..group_grants import (
    FilesystemGrantAction,
    FilesystemNamespaceGroupGrant,
    FilesystemNamespaceResource,
    FilesystemNodeGroupGrant,
    FilesystemNodeResource,
)
from ..models import AccessGrant, PrincipalType
from ..namespaces.models import NamespaceGrant, NamespacePolicy
from .namespaces import namespace_policies
from .schema import GRANT_PRINCIPAL, GRANT_TABLE, GRANT_TYPE, GrantRecord


def _node_acl_filter(group_id: str) -> AllOf[GrantRecord]:
    return AllOf(
        (
            Equals(GRANT_TYPE, PrincipalType.GROUP.value),
            Equals(GRANT_PRINCIPAL, group_id),
        )
    )


async def has_node_acl(session: ReadSession, group_id: str) -> bool:
    return (
        await session.find_one(
            GRANT_TABLE,
            Query(_node_acl_filter(group_id), AllFields(), Unordered(), limit=1),
        )
        is not None
    )


async def namespace_assignments(
    session: ReadSession, group_id: str
) -> Iterator[tuple[NamespacePolicy, NamespaceGrant]]:
    policies = await namespace_policies(session)
    return (
        (policy, grant)
        for policy in policies
        for grant in policy.grants
        if grant.principal.type == PrincipalType.GROUP
        and grant.principal.id == group_id
    )


def _node_actions(
    instance_id: GroupInstanceId, grant: AccessGrant
) -> Iterator[FilesystemNodeGroupGrant]:
    resource = FilesystemNodeResource(
        kind="filesystem_node",
        node_id=grant.node_id,
        issuer=grant.principal.issuer,
        scope="recursive" if grant.recursive else "node_only",
    )
    for permission in grant.permissions:
        yield FilesystemNodeGroupGrant(
            group_instance_id=instance_id,
            resource=resource,
            action=cast(FilesystemGrantAction, permission.value),
        )


def _namespace_actions(
    instance_id: GroupInstanceId, policy: NamespacePolicy, grant: NamespaceGrant
) -> Iterator[FilesystemNamespaceGroupGrant]:
    resource = FilesystemNamespaceResource(
        kind="filesystem_namespace",
        namespace_id=policy.id,
        root_node_id=policy.root_node_id,
        issuer=grant.principal.issuer,
        scope="recursive",
    )
    for permission in grant.permissions:
        yield FilesystemNamespaceGroupGrant(
            group_instance_id=instance_id,
            resource=resource,
            action=cast(FilesystemGrantAction, permission.value),
        )


async def _list_node_grants(
    session: ReadSession, group: GroupInstance
) -> tuple[FilesystemNodeGroupGrant, ...]:
    rows = await session.find_many(
        GRANT_TABLE,
        Query(_node_acl_filter(group.group_id), AllFields(), Unordered()),
    )
    return tuple(
        sorted(
            (
                grant
                for row in rows
                for grant in _node_actions(group.instance_id, row.payload)
            ),
            key=lambda grant: (
                grant.resource.node_id,
                grant.resource.issuer,
                grant.resource.scope,
                grant.action,
            ),
        )
    )


async def _list_namespace_grants(
    session: ReadSession, group: GroupInstance
) -> tuple[FilesystemNamespaceGroupGrant, ...]:
    assignments = await namespace_assignments(session, group.group_id)
    return tuple(
        sorted(
            (
                action
                for policy, grant in assignments
                for action in _namespace_actions(group.instance_id, policy, grant)
            ),
            key=lambda grant: (
                grant.resource.namespace_id,
                grant.resource.root_node_id,
                grant.resource.issuer,
                grant.action,
            ),
        )
    )


class _FilesystemGrantReader[ResourceT: GrantResource](
    GroupGrantReader[ResourceT, FilesystemGrantAction]
):
    def __init__(
        self,
        read_group: Callable[[GroupInstanceId], Awaitable[GroupInstance | None]],
        list_grants: Callable[
            [GroupInstance],
            Awaitable[tuple[GroupGrant[ResourceT, FilesystemGrantAction], ...]],
        ],
    ) -> None:
        self._read_group = read_group
        self._list_grants = list_grants

    async def list_for_group(
        self, instance_id: GroupInstanceId
    ) -> tuple[GroupGrant[ResourceT, FilesystemGrantAction], ...]:
        group = await self._read_group(instance_id)
        if group is None:
            return ()
        return await self._list_grants(group)


type NodeGroupGrantReader = GroupGrantReader[
    FilesystemNodeResource, FilesystemGrantAction
]
type NamespaceGroupGrantReader = GroupGrantReader[
    FilesystemNamespaceResource, FilesystemGrantAction
]


def filesystem_node_grant_reader(session: ReadSession) -> NodeGroupGrantReader:
    return _FilesystemGrantReader(
        partial(read_group_by_instance_id, session), partial(_list_node_grants, session)
    )


def filesystem_namespace_grant_reader(
    session: ReadSession,
) -> NamespaceGroupGrantReader:
    return _FilesystemGrantReader(
        partial(read_group_by_instance_id, session),
        partial(_list_namespace_grants, session),
    )


def bound_filesystem_node_grant_reader(group_read: RegisteredGroupRead) -> NodeGroupGrantReader:
    return _FilesystemGrantReader(group_read.resolve_instance, partial(_list_node_grants, group_read.session))


def bound_filesystem_namespace_grant_reader(group_read: RegisteredGroupRead) -> NamespaceGroupGrantReader:
    return _FilesystemGrantReader(group_read.resolve_instance, partial(_list_namespace_grants, group_read.session))


async def resolve_filesystem_grant_readers(
    session: ReadSession, group_id: str
) -> tuple[GroupInstanceId, NamespaceGroupGrantReader, NodeGroupGrantReader] | None:
    group_read = await bind_registered_group_read(session, group_id)
    if group_read is None:
        return None
    return (
        group_read.group.instance_id,
        bound_filesystem_namespace_grant_reader(group_read),
        bound_filesystem_node_grant_reader(group_read),
    )
