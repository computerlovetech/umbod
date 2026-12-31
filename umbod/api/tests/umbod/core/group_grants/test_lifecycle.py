from uuid import uuid4

import pytest

from umbod.core.filesystem.authorization.discovery import FILESYSTEM_DISCOVERY_CHANGED
from umbod.core.filesystem.models import (
    AccessGrant, Permission, Principal, PrincipalType, managed_principal,
)
from umbod.core.group_grants.contracts import (
    GrantSources, GrantTargetRegistry, StaleGrantSources, TargetPolicy, TargetRegistration,
)
from umbod.core.group_grants.lifecycle import delete_target_grants_in_session
from umbod.core.group_grants.models import GrantTarget
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import Database, ReadSession, TransactionMode
from umbod.infrastructure import create_access_control_driver


async def _unresolved(session: ReadSession, target: GrantTarget) -> GrantSources:
    raise StaleGrantSources


@pytest.mark.asyncio
async def test_cleanup_deletes_exact_typed_node_grants_and_invalidates_only_on_commit(database: Database) -> None:
    target = GrantTarget(kind="worker", target_id=uuid4().hex)
    peer = GrantTarget(kind="runner", target_id=target.target_id)
    policy = TargetPolicy("replacement", frozenset({"filesystem"}), frozenset())
    registry = GrantTargetRegistry(tuple(
        TargetRegistration(recipient.kind, policy, _unresolved, None, None) for recipient in (target, peer)
    ))
    local = managed_principal(target, "local")
    foreign = managed_principal(target, "foreign")
    retained = {
        managed_principal(peer, "local"),
        managed_principal(GrantTarget(kind=target.kind, target_id=uuid4().hex), "foreign"),
        Principal(type=PrincipalType.USER, issuer="local", id=local.id),
    }
    original = retained | {local, foreign}
    node = uuid4()
    access = create_access_control_driver(database=database)
    for principal in original:
        await access.add_grant(AccessGrant(
            node_id=node, principal=principal, permissions={Permission.DISCOVER}, recursive=False,
        ))
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)

    async def abort_removal() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await delete_target_grants_in_session(session, target, registry=registry)
            raise RuntimeError("abort removal")

    with pytest.raises(RuntimeError, match="abort removal"):
        await abort_removal()
    assert {grant.principal for grant in await access.list_grants(node)} == original
    assert await events.list_after(0, 100) == before

    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await delete_target_grants_in_session(session, target, registry=registry)
    assert {grant.principal for grant in await access.list_grants(node)} == retained
    after = await events.list_after(0, 100)
    assert [change.event.event_type for change in after[len(before):]] == [FILESYSTEM_DISCOVERY_CHANGED]
