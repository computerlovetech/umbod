from uuid import uuid4

import pytest

from tests.support.filesystem.sharing_policy import seed_legacy_grant
from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.filesystem.models import (
    AccessGrant,
    Ownership,
    Permission,
    Principal,
    PrincipalType,
)
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.filesystem.namespaces import (
    CreateSharedNamespace,
    NamespaceAccessChange,
    SharedNamespaceView,
)
from umbod.core.filesystem.stores.access_control import (
    DatabaseAccessControl,
    grant_key,
)
from umbod.core.filesystem.stores.group_usage import FilesystemGroupUsage
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.filesystem.stores.schema import GRANT_TABLE, GrantRecord
from umbod.core.groups.models import GroupInUse, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    PersistenceDecodingError,
    PersistenceRuntime,
    TransactionMode,
    UpsertCommand,
)
from tests.umbod.rest.user_catalogue.query_budget_support import (
    CountingReadSession,
    QueryCounts,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions", [set(), {Permission.READ}], ids=["empty", "read"]
)
async def test_group_acl_from_any_issuer_blocks_group_deletion_but_user_acl_does_not(
    filesystem_runtime: PersistenceRuntime,
    permissions: set[Permission],
) -> None:
    database = filesystem_runtime.database
    await create_group_management(database).register_group(RegisterGroup(group_id="team"))
    access = DatabaseAccessControl(database)
    node_id = uuid4()
    group = Principal(type=PrincipalType.GROUP, issuer="other-issuer", id="team")
    await access.add_grant(
        AccessGrant(
            node_id=node_id,
            principal=group,
            permissions=permissions,
            recursive=False,
        )
    )
    await access.add_grant(
        AccessGrant(
            node_id=node_id,
            principal=Principal(
                type=PrincipalType.USER, issuer="other-issuer", id="team"
            ),
            permissions={Permission.READ},
            recursive=False,
        )
    )

    assert await delete_group(database, "team") == GroupInUse()
    await access.remove_grant(node_id, group)
    assert await delete_group(database, "team") == GroupDeleted()


@pytest.mark.asyncio
async def test_group_ownership_alone_blocks_group_deletion(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    await create_group_management(database).register_group(RegisterGroup(group_id="team"))
    await DatabaseAccessControl(database).set_owner(
        Ownership(
            node_id=uuid4(),
            owner=Principal(type=PrincipalType.GROUP, issuer="other-issuer", id="team"),
        )
    )

    assert await delete_group(database, "team") == GroupInUse()


@pytest.mark.asyncio
async def test_namespace_assignment_short_circuits_node_acl_and_ownership_reads(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    group = await register_group_instance(database, "team")
    view = await DatabaseNamespaceRegistry(database).create(
        CreateSharedNamespace(
            name="Shared",
            description="",
            access_changes=[NamespaceAccessChange(**group.model_dump(), access="read")],
        ),
        "other-issuer",
    )
    assert isinstance(view, SharedNamespaceView)
    counts = QueryCounts()

    async with database.read_session() as session:
        assert await FilesystemGroupUsage(
            CountingReadSession(session, counts)
        ).is_in_use("team")

    assert counts.reads == {"mcp_permission_groups": 1, "filesystem_namespaces": 1}


@pytest.mark.asyncio
async def test_unregistered_legacy_acl_still_blocks_deletion_in_same_transaction(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    async with filesystem_runtime.database.session(
        mode=TransactionMode.SERIALIZED_WRITE
    ) as session:
        await seed_legacy_grant(
            session,
            AccessGrant(
                node_id=uuid4(),
                principal=Principal(
                    type=PrincipalType.GROUP, issuer="issuer", id="unregistered"
                ),
                permissions=set(),
                recursive=False,
            )
        )
        assert await read_group_instance(session, "unregistered") is None

        assert await FilesystemGroupUsage(session).is_in_use("unregistered")


@pytest.mark.asyncio
async def test_malformed_group_acl_aborts_deletion(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    groups = create_group_management(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    group = Principal(type=PrincipalType.GROUP, issuer="issuer", id="team")
    key = grant_key(uuid4(), group)
    corrupt = GrantRecord.model_construct(
        **key.model_dump(),
        payload=AccessGrant(
            node_id=uuid4(),
            principal=group,
            permissions={Permission.READ},
            recursive=False,
        ),
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(GRANT_TABLE, UpsertCommand(key=key, row=corrupt))

    with pytest.raises(PersistenceDecodingError):
        await delete_group(database, "team")

    assert [group.group_id for group in await groups.list_groups()] == ["team"]
