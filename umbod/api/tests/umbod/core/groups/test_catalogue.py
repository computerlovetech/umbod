from asyncio import CancelledError, Event, Task, create_task, gather, wait_for
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions, register_group_with_grants
from umbod.core.groups import (
    Group,
    GroupAlreadyExists,
    GroupDeleted,
    GroupDeletionRejection,
    GroupCatalogue,
    GroupCatalogueSession,
    GroupInUse,
    GroupInstanceLookup,
    GroupManagementService,
    PreparedGroupDeletion,
    RegisterGroup,
    RegisterGroupMetadata,
    UpdateGroupMetadata,
    GroupNotFound,
    GroupRevisionConflict,
)
from tests.support.groups import (
    InMemoryGroupCatalogue, delete_group, delete_group_in_session, delete_prepared_group, prepare_group,
)
from umbod.core.groups.stores.composition import create_group_catalogue, create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import Database, PersistenceBusyError, TransactionMode
from umbod.core.filesystem.errors import PolicyConflict
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.filesystem.models import (
    AccessGrant,
    Ownership,
    Principal,
    PrincipalType,
)
from umbod.core.filesystem.stores.access_control import (
    DatabaseAccessControl,
    SessionAccessControl,
)
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
    ConnectorPermissionPatch,
)
from umbod.core.permissions.factories import create_group_permission_store


class NoGroupUsage:
    async def is_in_use(self, group_id: str) -> bool:
        return False


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture(params=["memory", "database"])
async def catalogue(
    request: pytest.FixtureRequest, database: Database
) -> GroupCatalogue:
    if request.param == "memory":
        return InMemoryGroupCatalogue(NoGroupUsage())
    return create_group_catalogue(database)


@pytest.mark.asyncio
async def test_registration_is_exact_idempotent_and_grants_nothing(
    catalogue: GroupCatalogue,
) -> None:
    management = GroupManagementService(catalogue)
    for group_id in ("Team", "team", " team ", "a/b", "Team"):
        await management.register_group(RegisterGroup(group_id=group_id))
    assert tuple(group.group_id for group in await management.list_groups()) == (
        " team ",
        "Team",
        "a/b",
        "team",
    )
    async with catalogue.write() as session:
        assert await delete_group_in_session(session, "a/b", 1) == GroupDeleted()
    assert "a/b" not in {group.group_id for group in await management.list_groups()}


@pytest.mark.asyncio
async def test_concurrent_create_rejects_duplicate_without_overwrite(
    catalogue: GroupCatalogue,
) -> None:
    groups = GroupManagementService(catalogue)
    results = await gather(
        groups.create_group(RegisterGroupMetadata(group_id="team", label="One", description="first")),
        groups.create_group(RegisterGroupMetadata(group_id="team", label="Two", description="second")),
    )

    assert results.count(GroupAlreadyExists()) == 1
    assert await groups.list_groups() == tuple(result for result in results if isinstance(result, Group))


@pytest.mark.asyncio
async def test_prepared_delete_rejects_recreated_group_at_same_revision(
    catalogue: GroupCatalogue,
) -> None:
    groups = GroupManagementService(catalogue)
    registration = RegisterGroupMetadata(group_id="team", label="Team", description="")
    await groups.create_group(registration)
    old_target = await prepare_group(catalogue, "team", 1)
    assert isinstance(old_target, PreparedGroupDeletion)
    assert await delete_prepared_group(catalogue, old_target) == GroupDeleted()
    replacement = await groups.create_group(registration)

    assert await delete_prepared_group(catalogue, old_target) == GroupRevisionConflict()
    assert await groups.list_groups() == (replacement,)


@pytest.mark.asyncio
async def test_prepared_delete_rejects_stale_metadata(
    catalogue: GroupCatalogue,
) -> None:
    groups = GroupManagementService(catalogue)
    await groups.register_group(RegisterGroup(group_id="team"))
    target = await prepare_group(catalogue, "team", 1)
    assert isinstance(target, PreparedGroupDeletion)
    updated = await groups.update_group_metadata(
        "team", UpdateGroupMetadata(label="Updated Team", description="", expected_revision=1),
    )

    assert await delete_prepared_group(catalogue, target) == GroupRevisionConflict()
    assert await groups.list_groups() == (updated,)


@pytest.mark.asyncio
async def test_prepare_checks_revision_without_deleting_target(
    catalogue: GroupCatalogue,
) -> None:
    groups = GroupManagementService(catalogue)
    await groups.register_group(RegisterGroup(group_id="team"))

    assert await prepare_group(catalogue, "missing", 1) == GroupNotFound()
    assert await prepare_group(catalogue, "team", 2) == GroupRevisionConflict()
    prepared = await prepare_group(catalogue, "team", 1)
    assert isinstance(prepared, PreparedGroupDeletion)
    assert await groups.list_groups() == (prepared.group,)
    assert await delete_prepared_group(catalogue, prepared) == GroupDeleted()


@pytest.mark.parametrize("group_id", ["", " ", "\n\t"])
def test_new_registration_rejects_blank_values(group_id: str) -> None:
    with pytest.raises(ValidationError):
        RegisterGroup(group_id=group_id)


@pytest.mark.asyncio
async def test_catalogue_transaction_rolls_back(catalogue: GroupCatalogue) -> None:
    abort = RuntimeError("abort")

    async def register_and_abort() -> None:
        async with catalogue.write() as session:
            await session.register("rolled-back")
            raise abort

    with pytest.raises(RuntimeError, check=lambda failure: failure is abort):
        await register_and_abort()
    assert await catalogue.list_groups() == ()


def group_principal(group_id: str, issuer: str) -> Principal:
    return Principal(type=PrincipalType.GROUP, issuer=issuer, id=group_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("recursive", [False, True])
async def test_all_node_empty_or_recursive_grants_block_deletion(
    database: Database, recursive: bool
) -> None:
    management = create_group_management(database)
    policies = DatabaseAccessControl(database)
    grant = AccessGrant(
        node_id=uuid4(),
        principal=group_principal("shared", "issuer"),
        permissions=set(),
        recursive=recursive,
    )
    instances: GroupInstanceLookup = DatabaseGroupInstanceLookup(database)
    await management.register_group(RegisterGroup(group_id="shared"))
    await policies.add_grant(grant)
    original = await instances.find_group_instance("shared")
    assert original is not None
    assert await delete_group(database, "shared") == GroupInUse()
    assert await instances.find_group_instance("shared") == original
    assert await policies.list_grants(grant.node_id) == [grant]
    await policies.remove_grant(grant.node_id, grant.principal)
    assert tuple(group.group_id for group in await management.list_groups()) == (
        "shared",
    )
    await delete_group(database, "shared")
    assert await instances.find_group_instance("shared") is None
    await management.register_group(RegisterGroup(group_id="shared"))
    await policies.add_grant(grant)
    replacement = await instances.find_group_instance("shared")
    assert replacement is not None and replacement.instance_id != original.instance_id
    assert tuple(group.group_id for group in await management.list_groups()) == (
        "shared",
    )


@pytest.mark.asyncio
async def test_prepared_delete_rechecks_usage_added_after_preparation(database: Database) -> None:
    catalogue = create_group_catalogue(database)
    groups = create_group_management(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    target = await prepare_group(catalogue, "team", 1)
    assert isinstance(target, PreparedGroupDeletion)
    await DatabaseAccessControl(database).set_owner(
        Ownership(node_id=uuid4(), owner=group_principal("team", "issuer"))
    )

    assert await prepare_group(catalogue, "team", 1) == GroupInUse()
    assert await delete_prepared_group(catalogue, target) == GroupInUse()
    assert await groups.list_groups() == (target.group,)


@pytest.mark.asyncio
async def test_same_group_across_issuers_shares_registration_not_grants(
    database: Database,
) -> None:
    policies = DatabaseAccessControl(database)
    node_id = uuid4()
    grants = [
        AccessGrant(
            node_id=node_id,
            principal=group_principal("shared", issuer),
            permissions=set(),
            recursive=False,
        )
        for issuer in ("first", "second")
    ]
    await create_group_management(database).register_group(RegisterGroup(group_id="shared"))
    for grant in grants:
        await policies.add_grant(grant)
    assert tuple(
        group.group_id
        for group in await create_group_management(database).list_groups()
    ) == ("shared",)
    await policies.remove_grant(node_id, grants[0].principal)
    assert await delete_group(database, "shared") == GroupInUse()
    assert await policies.list_grants(node_id) == [grants[1]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "principal_type", [PrincipalType.USER, PrincipalType.SYSTEM, PrincipalType.GROUP]
)
async def test_ownership_blocks_deletion_only_for_group_principals(
    database: Database, principal_type: PrincipalType
) -> None:
    owner = Ownership(
        node_id=uuid4(),
        owner=Principal(type=principal_type, issuer="issuer", id="owner"),
    )
    management = create_group_management(database)
    if principal_type == PrincipalType.GROUP:
        await management.register_group(RegisterGroup(group_id="owner"))
    await DatabaseAccessControl(database).set_owner(owner)
    if principal_type == PrincipalType.GROUP:
        assert tuple(group.group_id for group in await management.list_groups()) == (
            "owner",
        )
        assert await delete_group(database, "owner") == GroupInUse()
    else:
        assert await management.list_groups() == ()
        assert await delete_group(database, "owner") == GroupNotFound()


@pytest.mark.asyncio
async def test_explicit_registration_and_grant_roll_back_with_transaction(
    database: Database,
) -> None:
    grant = AccessGrant(
        node_id=uuid4(),
        principal=group_principal("rollback", "issuer"),
        permissions=set(),
        recursive=False,
    )
    abort = RuntimeError("abort")

    async def grant_and_abort() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_group_in_session(session, "rollback")
            await SessionAccessControl(session).add_grant(grant)
            raise abort

    with pytest.raises(RuntimeError, check=lambda failure: failure is abort):
        await grant_and_abort()
    assert await create_group_management(database).list_groups() == ()
    assert await DatabaseAccessControl(database).list_grants(grant.node_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("capability", [False, True])
async def test_connector_permissions_guard_shared_deletion(
    database: Database, capability: bool
) -> None:
    store = await create_group_permission_store(database)
    connector_ids = () if capability else ("orphan",)
    capabilities = (ConnectorCapabilityRef("orphan", "tool", "tool"),) if capability else ()
    group = await register_group_with_grants(database, "connector", connector_ids, capabilities)
    assert await delete_group(database, "connector") == GroupInUse()
    await patch_group_permissions(
        database, group, ConnectorPermissionPatch(
            connectors=tuple(ConnectorPermissionUpdate(target, "disabled") for target in connector_ids),
            capabilities=tuple(CapabilityPermissionUpdate(target, "disabled") for target in capabilities),
        )
    )
    await delete_group(database, "connector")
    assert await store.list_all_group_permissions() == ()


@pytest.mark.asyncio
async def test_deleting_one_empty_group_does_not_affect_other_groups(database: Database) -> None:
    management = create_group_management(database)
    await management.register_group(RegisterGroup(group_id="future-team"))
    store = await create_group_permission_store(database)
    tool = ConnectorCapabilityRef("test", "tool", "echo")
    await register_group_with_grants(database, "engineering", (), (tool,))

    assert await delete_group(database, "future-team") == GroupDeleted()

    assert tuple(group.group_id for group in await management.list_groups()) == ("engineering",)
    assert await store.list_group_permissions("engineering") == GroupPermissionSet(
        "engineering", (), (tool,)
    )


@pytest.mark.asyncio
async def test_prepared_database_does_not_add_startup_groups_or_grants(
    database: Database,
) -> None:
    assert await create_group_management(database).list_groups() == ()
    assert await DatabaseAccessControl(database).list_grants(uuid4()) == []


@pytest.mark.asyncio
async def test_grant_first_serializes_delete_and_rejects_it(database: Database) -> None:
    management = create_group_management(database)
    grant = AccessGrant(
        node_id=uuid4(),
        principal=group_principal("racing", "issuer"),
        permissions=set(),
        recursive=False,
    )
    started = Event()

    await management.register_group(RegisterGroup(group_id="racing"))

    async def delete_after_grant_started() -> GroupDeleted | GroupDeletionRejection:
        started.set()
        return await delete_group(database, "racing")

    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await SessionAccessControl(session).add_grant(grant)
        deletion = create_task(delete_after_grant_started())
        await started.wait()
    assert await wait_for(deletion, 5) == GroupInUse()
    assert tuple(group.group_id for group in await management.list_groups()) == (
        "racing",
    )


@pytest.mark.asyncio
async def test_delete_first_serializes_grant_and_rejects_later_grant(
    database: Database,
) -> None:
    catalogue = create_group_catalogue(database)
    management = GroupManagementService(catalogue)
    await management.register_group(RegisterGroup(group_id="racing"))
    grant = AccessGrant(
        node_id=uuid4(),
        principal=group_principal("racing", "issuer"),
        permissions=set(),
        recursive=False,
    )
    started = Event()

    async def grant_after_delete_started() -> None:
        started.set()
        await DatabaseAccessControl(database).add_grant(grant)

    async with catalogue.write() as session:
        assert await delete_group_in_session(session, "racing", 1) == GroupDeleted()
        granting = create_task(grant_after_delete_started())
        await started.wait()
    with pytest.raises(PolicyConflict, match="Group is not registered"):
        await wait_for(granting, 5)
    assert await management.list_groups() == ()
    assert await DatabaseAccessControl(database).list_grants(grant.node_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("principal_type", [PrincipalType.USER, PrincipalType.SYSTEM])
async def test_non_group_grants_do_not_register_groups(
    database: Database, principal_type: PrincipalType
) -> None:
    grant = AccessGrant(
        node_id=uuid4(),
        principal=Principal(type=principal_type, issuer="issuer", id="not-a-group"),
        permissions=set(),
        recursive=False,
    )
    await DatabaseAccessControl(database).add_grant(grant)
    assert await create_group_management(database).list_groups() == ()


@pytest.mark.asyncio
async def test_metadata_updates_preserve_identity_and_duplicate_registration(catalogue: GroupCatalogue) -> None:
    management = GroupManagementService(catalogue)
    await management.register_group_metadata(RegisterGroupMetadata(group_id="provider/team", label=" Team ", description="Original"))
    assert (await management.list_groups())[0].label == "Team"
    updated = await management.update_group_metadata("provider/team", UpdateGroupMetadata(label=" Edited ", description="Updated", expected_revision=1))
    assert isinstance(updated, Group)
    assert updated.group_id == "provider/team"
    assert updated.label == "Edited"
    assert updated.revision == 2
    await management.register_group(RegisterGroup(group_id="provider/team"))
    await management.register_group_metadata(RegisterGroupMetadata(group_id="provider/team", label="Replacement", description="Ignored"))
    assert await management.list_groups() == (updated,)
    stale = await management.update_group_metadata(
        "provider/team", UpdateGroupMetadata(label="Stale", description="", expected_revision=1),
    )
    assert stale == GroupRevisionConflict()
    assert await management.list_groups() == (updated,)


@pytest.mark.asyncio
async def test_instance_survives_metadata_update_and_duplicate_registration(database: Database) -> None:
    group_id = " Provider/Team "
    management = create_group_management(database)
    instances: GroupInstanceLookup = DatabaseGroupInstanceLookup(database)
    await management.register_group_metadata(RegisterGroupMetadata(group_id=group_id, label="Original", description=""))
    original = await instances.find_group_instance(group_id)
    assert original is not None and original.group_id == group_id
    assert await instances.find_group_instance(group_id.strip()) is None

    updated = await management.update_group_metadata(
        group_id, UpdateGroupMetadata(label="Edited", description="Preserved", expected_revision=1),
    )
    assert await instances.find_group_instance(group_id) == original
    await management.register_group(RegisterGroup(group_id=group_id))
    await management.register_group_metadata(RegisterGroupMetadata(group_id=group_id, label="Ignored", description=""))

    assert await instances.find_group_instance(group_id) == original
    assert [group.model_dump() for group in await management.list_groups()] == [
        {"group_id": group_id, "label": "Edited", "description": "Preserved", "revision": 2},
    ]
    assert isinstance(updated, Group)
    assert "instance_id" not in updated.model_dump()
    [entry] = await create_group_catalogue(database).list_catalogue()
    assert entry.model_dump() == {**updated.model_dump(), "instance_id": original.instance_id}


@pytest.mark.asyncio
async def test_unknown_metadata_update_does_not_register_group(catalogue: GroupCatalogue) -> None:
    management = GroupManagementService(catalogue)
    missing = await management.update_group_metadata(
        "absent", UpdateGroupMetadata(label="Team", description="", expected_revision=1),
    )
    assert missing == GroupNotFound()
    assert await management.list_groups() == ()


@pytest.mark.asyncio
async def test_concurrent_metadata_updates_have_one_winner(database: Database) -> None:
    management = create_group_management(database)
    await management.register_group(RegisterGroup(group_id="team"))
    results = await gather(
        management.update_group_metadata("team", UpdateGroupMetadata(label="First", description="", expected_revision=1)),
        management.update_group_metadata("team", UpdateGroupMetadata(label="Second", description="", expected_revision=1)),
    )
    assert results.count(GroupRevisionConflict()) == 1
    assert await management.list_groups() == tuple(result for result in results if isinstance(result, Group))
    assert (await management.list_groups())[0].revision == 2


class CatalogueWithGatedExit:
    def __init__(
        self, catalogue: GroupCatalogue, before_exit: Callable[[], Awaitable[None]]
    ) -> None:
        self._catalogue = catalogue
        self._before_exit = before_exit

    async def list_groups(self) -> tuple[Group, ...]:
        return await self._catalogue.list_groups()

    @asynccontextmanager
    async def write(self) -> AsyncIterator[GroupCatalogueSession]:
        async with self._catalogue.write() as session:
            yield session
            await self._before_exit()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["update", "delete-prepared"])
@pytest.mark.parametrize("failure_type", [PersistenceBusyError, RuntimeError, None])
async def test_group_mutation_does_not_report_success_when_transaction_exit_fails(
    database: Database, operation: str, failure_type: type[Exception] | None
) -> None:
    catalogue = create_group_catalogue(database)
    groups = GroupManagementService(catalogue)
    await groups.register_group(RegisterGroup(group_id="team"))
    original = await groups.list_groups()
    exiting, release = Event(), Event()
    failure = failure_type("Transaction exit failed") if failure_type is not None else None

    async def before_exit() -> None:
        exiting.set()
        await release.wait()
        if failure is not None:
            raise failure

    gated = CatalogueWithGatedExit(catalogue, before_exit)
    command = UpdateGroupMetadata(label="Updated", description="", expected_revision=1)
    mutation: Task[object]
    if operation == "update":
        mutation = create_task(GroupManagementService(gated).update_group_metadata("team", command))
    else:
        prepared = await prepare_group(catalogue, "team", 1)
        assert isinstance(prepared, PreparedGroupDeletion)
        mutation = create_task(delete_prepared_group(gated, prepared))
    try:
        await wait_for(exiting.wait(), 5)
        assert not mutation.done()
        if failure is None:
            assert mutation.cancel()
            with pytest.raises(CancelledError):
                await mutation
            assert mutation.cancelled()
        else:
            release.set()
            with pytest.raises(type(failure)) as caught:
                await wait_for(mutation, 5)
            assert caught.value is failure
    finally:
        if not mutation.done():
            mutation.cancel()
            await gather(mutation, return_exceptions=True)
    assert await groups.list_groups() == original


def test_legacy_table_reexport_is_the_same_object() -> None:
    from umbod.core.groups.stores.schema import GROUP_TABLE
    from umbod.core.permissions.stores.schema import GROUP_TABLE as LEGACY_GROUP_TABLE

    assert GROUP_TABLE is LEGACY_GROUP_TABLE
