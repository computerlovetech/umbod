from asyncio import gather
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.groups import delete_prepared_group, prepare_group
from tests.support.provider_group_mappings import reset_mappings, set_mappings
from umbod.core.groups import GroupDeleted, GroupMapped, PreparedGroupDeletion, RegisterGroup
from umbod.core.groups.stores.composition import create_group_catalogue, create_group_management
from umbod.core.persistence import Database, PersistenceOperationError, TransactionMode
from umbod.core.system_settings import (
    SettingsSource,
    SettingsStorageUnavailable,
    UpdateSystemSettings,
    create_system_settings_service,
)
from umbod.core.system_settings.provider_group_mappings import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    PreparedMappingReset,
    ProviderGroupMappingsRevisionConflict,
    SetProviderGroupMappings,
    ProviderGroupMapping,
    UnregisteredMappingGroups,
    create_provider_group_mappings_service,
    prepare_mapping_reset_in_session,
    reset_prepared_mappings_in_session,
)

_ADMINISTRATOR = "administrator"


@asynccontextmanager
async def _open_database(path: Path) -> AsyncIterator[Database]:
    runtime = await prepared_sqlite_runtime(path)
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sqlite_persists_empty_override_and_reset_independently_of_approval(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.sqlite"
    async with _open_database(path) as database:
        mappings = create_provider_group_mappings_service(database)
        approval = create_system_settings_service(database)
        default = await mappings.get(_ADMINISTRATOR)
        assert default.source is SettingsSource.BUILT_IN_DEFAULT
        assert default.mappings == ()

        saved_mappings = await set_mappings(mappings, ())
        assert saved_mappings.source is SettingsSource.ADMIN_OVERRIDE
        saved_approval = await approval.set_settings(
            _ADMINISTRATOR,
            UpdateSystemSettings(require_mcp_file_deletion_approval=False),
        )
        assert await mappings.get(_ADMINISTRATOR) == saved_mappings

    async with _open_database(path) as database:
        mappings = create_provider_group_mappings_service(database)
        approval = create_system_settings_service(database)
        assert await mappings.get(_ADMINISTRATOR) == saved_mappings

        await reset_mappings(database, saved_mappings)
        assert await mappings.get(_ADMINISTRATOR) == default
        assert await approval.get_effective_settings(_ADMINISTRATOR) == saved_approval

    async with _open_database(path) as database:
        mappings = create_provider_group_mappings_service(database)
        assert await mappings.get(_ADMINISTRATOR) == default


@pytest.mark.asyncio
async def test_reset_cannot_succeed_when_sqlite_ignores_the_delete(tmp_path: Path) -> None:
    path = tmp_path / "settings.sqlite"
    async with _open_database(path) as database:
        mappings = create_provider_group_mappings_service(database)
        saved = await set_mappings(mappings, ())
        async with aiosqlite.connect(path) as connection:
            await connection.execute(
                "CREATE TRIGGER ignore_reset BEFORE DELETE ON provider_group_mapping_settings BEGIN SELECT RAISE(IGNORE); END"
            )
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            target = await prepare_mapping_reset_in_session(session, saved.revision)
            assert isinstance(target, PreparedMappingReset)
            with pytest.raises(PersistenceOperationError):
                await reset_prepared_mappings_in_session(session, target)
        assert await mappings.get(_ADMINISTRATOR) == saved


@pytest.mark.asyncio
async def test_sqlite_persists_whole_list_replacement_after_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings.sqlite"
    first = ProviderGroupMapping(
        external_value="external", group_id="accepted"
    )
    second = ProviderGroupMapping(
        external_value="another-external", group_id="accepted"
    )
    async with _open_database(path) as database:
        await create_group_management(database).register_group(
            RegisterGroup(group_id="accepted")
        )
        mappings = create_provider_group_mappings_service(database)

        await set_mappings(mappings, (first,))
        saved = await set_mappings(mappings, (second, first))
        rejected = await mappings.update(
            _ADMINISTRATOR, SetProviderGroupMappings(
                operation="set", expected_revision=saved.revision,
                mappings=(first, ProviderGroupMapping(external_value="staff", group_id="unregistered")),
            ),
        )
        assert rejected == UnregisteredMappingGroups(indexes=(1,), field="mappings")

    async with _open_database(path) as database:
        mappings = create_provider_group_mappings_service(database)
        assert await mappings.get(_ADMINISTRATOR) == saved
        assert saved.mappings == (second, first)


@pytest.mark.asyncio
async def test_sqlite_concurrent_first_writes_return_winner_and_conflict(tmp_path: Path) -> None:
    path = tmp_path / "concurrent.sqlite"
    async with _open_database(path) as first, _open_database(path) as second:
        await create_group_management(first).register_group(RegisterGroup(group_id="team"))
        left = create_provider_group_mappings_service(first)
        right = create_provider_group_mappings_service(second)
        initial = await left.get(_ADMINISTRATOR)
        pair = ProviderGroupMapping(external_value="staff", group_id="team")
        results = await gather(
            left.update(_ADMINISTRATOR, SetProviderGroupMappings(
                operation="set", mappings=(), expected_revision=initial.revision,
            )),
            right.update(_ADMINISTRATOR, EditProviderGroupMappings(
                operation="edit", add=(pair,), expected_revision=initial.revision,
            )),
        )
        (winner,) = (result for result in results if isinstance(result, EffectiveProviderGroupMappings))
        assert results.count(ProviderGroupMappingsRevisionConflict()) == 1
        assert await left.get(_ADMINISTRATOR) == winner
        assert await right.get(_ADMINISTRATOR) == winner


@pytest.mark.asyncio
async def test_sqlite_concurrent_delete_and_mapping_cannot_leave_dangling_pair(tmp_path: Path) -> None:
    path = tmp_path / "deletion.sqlite"
    async with _open_database(path) as first, _open_database(path) as second:
        groups = create_group_management(first)
        await groups.register_group(RegisterGroup(group_id="team"))
        catalogue = create_group_catalogue(first)
        prepared = await prepare_group(catalogue, "team", 1)
        assert isinstance(prepared, PreparedGroupDeletion)
        service = create_provider_group_mappings_service(second)
        initial = await service.get(_ADMINISTRATOR)
        pair = ProviderGroupMapping(external_value="staff", group_id="team")
        edit = EditProviderGroupMappings(operation="edit", add=(pair,), expected_revision=initial.revision)
        deletion, result = await gather(delete_prepared_group(catalogue, prepared), service.update(_ADMINISTRATOR, edit))
        if isinstance(deletion, GroupDeleted):
            assert result == UnregisteredMappingGroups(indexes=(0,), field="add")
            assert await service.get(_ADMINISTRATOR) == initial
        else:
            assert deletion == GroupMapped()
            assert isinstance(result, EffectiveProviderGroupMappings)
            assert result.mappings == (pair,)
            assert await service.get(_ADMINISTRATOR) == result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored_settings",
    ['["private stored value"', '[{"external_value":"private stored value","group_id":42}]'],
    ids=["invalid-json", "invalid-mapping"],
)
async def test_invalid_stored_mappings_are_reported_without_payload_details(
    tmp_path: Path, stored_settings: str,
) -> None:
    path = tmp_path / "settings.sqlite"
    async with _open_database(path) as database:
        async with aiosqlite.connect(path) as connection:
            await connection.execute(
                "INSERT INTO provider_group_mapping_settings (singleton, settings) VALUES (1, ?)",
                (stored_settings,),
            )
            await connection.commit()

        mappings = create_provider_group_mappings_service(database)
        with pytest.raises(SettingsStorageUnavailable, match=r"^System settings storage is unavailable$") as raised:
            await mappings.get(_ADMINISTRATOR)

    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
