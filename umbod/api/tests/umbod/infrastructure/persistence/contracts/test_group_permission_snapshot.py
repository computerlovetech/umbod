import asyncio

import pytest

from tests.support.connector_permissions import register_group_with_grants
from umbod.core.groups.stores.reads import read_registered_group_ids
from umbod.core.groups.stores.registration import register_group_in_session
from umbod.core.permissions import CapabilityPermissionUpdate, ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.capability_grants import apply_capability_updates
from umbod.core.permissions.stores.schema import CapabilityRecipient
from umbod.core.persistence import Database, ReadSession, TransactionMode
from umbod.infrastructure.persistence.schema_preparation import prepare_application_schema


@pytest.mark.asyncio
async def test_writer_after_catalogue_read_is_visible_only_on_next_snapshot(
    database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await prepare_application_schema(database)
    search = ConnectorCapabilityRef("files", "tool", "search")
    group = await register_group_with_grants(database, "old", (), (search,))
    reader = await create_group_permission_store(database)

    async def change_groups() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await register_group_in_session(session, "new")
            await apply_capability_updates(
                session, CapabilityRecipient(target_kind="group", target_id=group.group_id),
                (CapabilityPermissionUpdate(search, "disabled"),),
            )

    async def interleaving_reader(session: ReadSession) -> frozenset[str]:
        group_ids = await read_registered_group_ids(session)
        await asyncio.wait_for(change_groups(), timeout=5)
        return group_ids

    with monkeypatch.context() as patch:
        patch.setattr("umbod.core.permissions.stores.service.read_registered_group_ids", interleaving_reader)
        earlier = await reader.list_all_group_permissions()
    later = await reader.list_all_group_permissions()

    assert earlier == (GroupPermissionSet("old", (), (search,)),)
    assert later == (GroupPermissionSet("new", (), ()), GroupPermissionSet("old", (), ()))
