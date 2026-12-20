from typing import Final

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
    EffectiveProviderGroupMappings,
    ProviderGroupMappings,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    ResetProviderGroupMappings,
    UpdateProviderGroupMappings,
)
from .schema import (
    MAPPINGS_KEY,
    PROVIDER_GROUP_MAPPINGS_TABLE,
    ProviderGroupMappingsKey,
    ProviderGroupMappingsRow,
    StoredProviderGroupMappings,
)

_SINGLETON: Final[int] = 1


async def read_saved_provider_group_mappings(
    session: ReadSession,
) -> ProviderGroupMappings | SettingsNotConfigured:
    row = await session.find_one(
        PROVIDER_GROUP_MAPPINGS_TABLE,
        Query(Equals(MAPPINGS_KEY, _SINGLETON), AllFields(), Unordered()),
    )
    if row is None:
        return SettingsNotConfigured.UNSET
    return row.settings.root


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

    async def update(self, command: UpdateProviderGroupMappings) -> ProviderGroupMappingsUpdateResult:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                result = await _update(session, command)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return result
        raise failure from None


async def _update(
    session: DatabaseSession, command: UpdateProviderGroupMappings
) -> ProviderGroupMappingsUpdateResult:
    saved = await read_saved_provider_group_mappings(session)
    current = check_revision(snapshot(saved), command.expected_revision)
    if isinstance(current, ProviderGroupMappingsRevisionConflict):
        return current
    if isinstance(command, ResetProviderGroupMappings):
        if saved is not SettingsNotConfigured.UNSET:
            await session.delete(
                PROVIDER_GROUP_MAPPINGS_TABLE,
                DeleteQuery(Equals(MAPPINGS_KEY, _SINGLETON)),
            )
        return snapshot(SettingsNotConfigured.UNSET)
    result = apply_change(current.mappings, command, await read_registered_group_ids(session))
    if isinstance(result, EffectiveProviderGroupMappings):
        await session.upsert(
            PROVIDER_GROUP_MAPPINGS_TABLE,
            UpsertCommand(
                key=ProviderGroupMappingsKey(singleton=_SINGLETON),
                row=ProviderGroupMappingsRow(
                    singleton=_SINGLETON, settings=StoredProviderGroupMappings(result.mappings)
                ),
            ),
        )
    return result
