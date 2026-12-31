from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.core.filesystem import (
    AccessControlDriver,
    AccessGrant,
    Ownership,
    OwnershipNotFound,
    Permission,
    Principal,
    PrincipalType,
)
from umbod.infrastructure import create_access_control_driver
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.filesystem.errors import PolicyConflict
from umbod.core.filesystem.stores.access_control import SessionAccessControl
from umbod.core.filesystem.stores.sharing import DatabaseSharingTransactions
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups.stores.reads import read_registered_group_ids
from umbod.core.persistence import PersistenceRuntime, TransactionMode


@pytest.fixture
def policies(filesystem_runtime: PersistenceRuntime) -> AccessControlDriver:
    return create_access_control_driver(database=filesystem_runtime.database)


@pytest.mark.parametrize(
    "missing_field", ["permissions", "recursive", "principal", "node_id"]
)
def test_grant_contract_requires_explicit_fields(missing_field: str) -> None:
    values: dict[str, object] = {
        "node_id": uuid4(),
        "principal": Principal(type=PrincipalType.USER, issuer="provider", id="one"),
        "permissions": set(),
        "recursive": False,
    }
    del values[missing_field]
    with pytest.raises(ValidationError):
        AccessGrant.model_validate(values)


def principal(identifier: str) -> Principal:
    return Principal(type=PrincipalType.USER, issuer="provider", id=identifier)


@pytest.mark.asyncio
async def test_opaque_node_owner_is_missing_until_explicitly_assigned(
    policies: AccessControlDriver,
) -> None:
    node_id = uuid4()
    with pytest.raises(OwnershipNotFound):
        await policies.get_owner(node_id)
    first = Ownership(node_id=node_id, owner=principal("first"))
    await policies.set_owner(first)
    second = Ownership(node_id=node_id, owner=principal("second"))
    await policies.set_owner(second)
    assert await policies.get_owner(node_id) == second


@pytest.mark.asyncio
async def test_grant_replacement_preserves_empty_permissions_and_removal_is_idempotent(
    policies: AccessControlDriver,
) -> None:
    node_id = uuid4()
    subject = principal("reader")
    assert tuple(await policies.list_grants(node_id)) == ()
    await policies.add_grant(
        AccessGrant(
            node_id=node_id,
            principal=subject,
            permissions={Permission.READ},
            recursive=True,
        )
    )
    replacement = AccessGrant(
        node_id=node_id, principal=subject, permissions=set(), recursive=False
    )
    await policies.add_grant(replacement)
    await policies.add_grant(replacement)
    assert tuple(await policies.list_grants(node_id)) == (replacement,)
    await policies.remove_grant(node_id, subject)
    await policies.remove_grant(node_id, subject)
    assert tuple(await policies.list_grants(node_id)) == ()


@pytest.mark.asyncio
async def test_principal_identity_uses_all_three_components(
    policies: AccessControlDriver, filesystem_runtime: PersistenceRuntime,
) -> None:
    await register_group_instance(filesystem_runtime.database, "one")
    node_id = uuid4()
    subjects = [
        principal("one"),
        principal("two"),
        Principal(type=PrincipalType.GROUP, issuer="provider", id="one"),
        Principal(type=PrincipalType.USER, issuer="other", id="one"),
    ]
    for subject in subjects:
        await policies.add_grant(
            AccessGrant(
                node_id=node_id,
                principal=subject,
                permissions={Permission.DISCOVER},
                recursive=False,
            )
        )
    await policies.remove_grant(node_id, subjects[0])
    assert {grant.principal for grant in await policies.list_grants(node_id)} == set(
        subjects[1:]
    )


@pytest.mark.asyncio
async def test_missing_exact_group_rejects_owner_and_grant_before_writing(
    filesystem_runtime: PersistenceRuntime,
) -> None:
    database = filesystem_runtime.database
    await register_group_instance(database, "team")
    node_id = uuid4()
    owner = Ownership(node_id=node_id, owner=principal("original"))
    group = Principal(type=PrincipalType.GROUP, issuer="provider", id=" team ")
    grant = AccessGrant(node_id=node_id, principal=group, permissions={Permission.READ}, recursive=True)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        access = SessionAccessControl(session)
        await access.set_owner(owner)
        with pytest.raises(PolicyConflict, match="Group is not registered"):
            await access.set_owner(Ownership(node_id=node_id, owner=group))
        with pytest.raises(PolicyConflict, match="Group is not registered"):
            await access.add_grant(grant)
        assert await access.get_owner(node_id) == owner
        assert await access.list_grants(node_id) == []
        assert await read_registered_group_ids(session) == {"team"}


@pytest.mark.asyncio
async def test_scoped_sharing_writer_rejects_missing_group_and_rolls_back_batch(
    filesystem_runtime: PersistenceRuntime, policies: AccessControlDriver,
) -> None:
    database = filesystem_runtime.database
    await register_group_instance(database, "team")
    node_id = uuid4()
    transactions = DatabaseSharingTransactions(database, registry=DEFAULT_TARGET_REGISTRY)
    grant = AccessGrant(
        node_id=node_id, principal=Principal(type=PrincipalType.GROUP, issuer="provider", id="team"),
        permissions={Permission.READ}, recursive=False,
    )
    missing = Principal(type=PrincipalType.GROUP, issuer="provider", id="missing")

    async def write_batch() -> None:
        async with transactions.transaction() as session:
            assert await session.groups.registered_group_ids() == {"team"}
            await session.grants.upsert(grant)
            assert await session.access_control.list_grants(node_id) == [grant]
            await session.grants.upsert(grant.model_copy(update={"principal": missing}))

    with pytest.raises(PolicyConflict, match="Group is not registered"):
        await write_batch()
    assert await policies.list_grants(node_id) == []


@pytest.mark.asyncio
async def test_mutable_permission_observations_are_detached(
    policies: AccessControlDriver,
) -> None:
    node_id = uuid4()
    grant = AccessGrant(
        node_id=node_id,
        principal=principal("one"),
        permissions={Permission.READ},
        recursive=False,
    )
    await policies.add_grant(grant)
    grant.permissions.add(Permission.WRITE)
    observed = (await policies.list_grants(node_id))[0]
    assert observed.permissions == {Permission.READ}
    observed.permissions.clear()
    assert (await policies.list_grants(node_id))[0].permissions == {Permission.READ}
