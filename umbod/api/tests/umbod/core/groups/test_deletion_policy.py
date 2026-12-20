from asyncio import gather
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.groups import (
    GroupDeleted,
    GroupMapped,
    PreparedGroupDeletion,
    RegisterGroup,
)
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.persistence import Database
from tests.support.provider_group_mappings import set_mappings
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMapping,
    SetProviderGroupMappings,
    UnregisteredMappingGroups,
    create_provider_group_mappings_service,
)


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_saved_mapping_blocks_both_prepare_and_prepared_delete(database: Database) -> None:
    groups = create_group_management(database)
    settings = create_provider_group_mappings_service(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    prepared = await groups.prepare_delete_group("team", 1)
    assert isinstance(prepared, PreparedGroupDeletion)
    await set_mappings(settings, (ProviderGroupMapping(external_value="staff", group_id="team"),))

    assert await groups.prepare_delete_group("team", 1) == GroupMapped()
    assert await groups.delete_prepared_group(prepared) == GroupMapped()
    assert await groups.list_groups() == (prepared.group,)


@pytest.mark.asyncio
async def test_concurrent_mapping_save_and_group_delete_cannot_both_succeed(database: Database) -> None:
    groups = create_group_management(database)
    settings = create_provider_group_mappings_service(database)
    await groups.register_group(RegisterGroup(group_id="team"))
    prepared = await groups.prepare_delete_group("team", 1)
    assert isinstance(prepared, PreparedGroupDeletion)
    mapping = ProviderGroupMapping(external_value="staff", group_id="team")

    initial = await settings.get("administrator")
    change = SetProviderGroupMappings(operation="set", mappings=(mapping,), expected_revision=initial.revision)
    delete_result, save_result = await gather(
        groups.delete_prepared_group(prepared),
        settings.update("administrator", change),
    )

    if isinstance(delete_result, GroupDeleted):
        assert isinstance(save_result, UnregisteredMappingGroups)
        assert not await groups.list_groups()
    else:
        assert delete_result == GroupMapped()
        assert (await settings.get("administrator")).mappings == (mapping,)
