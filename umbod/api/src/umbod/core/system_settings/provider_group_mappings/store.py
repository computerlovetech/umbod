from typing import Final
from uuid import uuid4

from umbod.core.groups.stores.reads import read_registered_group_ids
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from ..errors import SettingsStorageUnavailable
from ..ports import SettingsNotConfigured
from .changes import apply_change, check_revision, snapshot
from .models import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    PreparedMappingReset,
    ProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevision,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    SetProviderGroupMappings,
)
from .schema import (
    MAPPINGS_KEY,
    PROVIDER_GROUP_MAPPINGS_TABLE,
    MappingOverride,
    ProviderGroupMappingsKey,
    ProviderGroupMappingsRow,
    StoredProviderGroupMappings,
)

_SINGLETON: Final[int] = 1


async def _read_override(session: ReadSession) -> StoredProviderGroupMappings | SettingsNotConfigured:
    row = await session.find_one(
        PROVIDER_GROUP_MAPPINGS_TABLE,
        Query(Equals(MAPPINGS_KEY, _SINGLETON), AllFields(), Unordered()),
    )
    if row is None:
        return SettingsNotConfigured.UNSET
    return row.settings


async def read_saved_provider_group_mappings(
    session: ReadSession,
) -> ProviderGroupMappings | SettingsNotConfigured:
    saved = await _read_override(session)
    return saved if saved is SettingsNotConfigured.UNSET else saved.mappings


async def prepare_mapping_reset_in_session(
    session: ReadSession, expected_revision: ProviderGroupMappingsRevision,
) -> PreparedMappingReset | EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
    saved = await _read_override(session)
    mappings = saved if saved is SettingsNotConfigured.UNSET else saved.mappings
    current = check_revision(snapshot(mappings), expected_revision)
    if isinstance(current, ProviderGroupMappingsRevisionConflict) or saved is SettingsNotConfigured.UNSET:
        return current
    return PreparedMappingReset(override=current, generation=saved.generation)


async def reset_prepared_mappings_in_session(
    session: DatabaseSession, target: PreparedMappingReset,
) -> EffectiveProviderGroupMappings | ProviderGroupMappingsRevisionConflict:
    if await prepare_mapping_reset_in_session(session, target.override.revision) != target:
        return ProviderGroupMappingsRevisionConflict()
    removed = await session.delete(PROVIDER_GROUP_MAPPINGS_TABLE, DeleteQuery(Equals(MAPPINGS_KEY, _SINGLETON)))
    if removed != 1:
        raise PersistenceOperationError("Expected exactly one provider group mapping override")
    return snapshot(SettingsNotConfigured.UNSET)


class DatabaseProviderGroupMappingsStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self) -> ProviderGroupMappings | SettingsNotConfigured:
        try:
            async with self._database.read_session() as session:
                mappings = await read_saved_provider_group_mappings(session)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return mappings
        raise failure from None

    async def update(self, command: ProviderGroupMappingsChange) -> ProviderGroupMappingsUpdateResult:
        if not isinstance(command, (SetProviderGroupMappings, EditProviderGroupMappings)):
            raise TypeError("Expected a mapping set or edit")
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                result = await _update(session, command)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return result
        raise failure from None


async def _update(
    session: DatabaseSession, command: ProviderGroupMappingsChange
) -> ProviderGroupMappingsUpdateResult:
    saved = await read_saved_provider_group_mappings(session)
    current = check_revision(snapshot(saved), command.expected_revision)
    if isinstance(current, ProviderGroupMappingsRevisionConflict):
        return current
    result = apply_change(current.mappings, command, await read_registered_group_ids(session))
    if isinstance(result, EffectiveProviderGroupMappings):
        await session.upsert(
            PROVIDER_GROUP_MAPPINGS_TABLE,
            UpsertCommand(
                key=ProviderGroupMappingsKey(singleton=_SINGLETON),
                row=ProviderGroupMappingsRow(
                    singleton=_SINGLETON,
                    settings=StoredProviderGroupMappings(MappingOverride(generation=uuid4(), mappings=result.mappings)),
                ),
            ),
        )
    return result
