from typing import Final

from pydantic import ValidationError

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

from .errors import SettingsStorageUnavailable
from .models import SystemSettings, UpdateMcpFilesystemSettings, UpdatePortableConnectorSettings, UpdateSystemSettings
from .ports import SettingsNotConfigured
from .schema import (
    SYSTEM_SETTINGS_KEY,
    SYSTEM_SETTINGS_TABLE,
    SystemSettingsKey,
    SystemSettingsRow,
)

_SINGLETON: Final[int] = 1


async def _read_settings_row(session: ReadSession) -> SystemSettingsRow | None:
    return await session.find_one(
        SYSTEM_SETTINGS_TABLE,
        Query(Equals(SYSTEM_SETTINGS_KEY, _SINGLETON), AllFields(), Unordered()),
    )


async def read_settings_in_session(session: ReadSession) -> SystemSettings:
    row = await _read_settings_row(session)
    return SystemSettings() if row is None else row.settings


async def portable_authoring_disabled_in_session(session: ReadSession) -> bool:
    settings = await read_settings_in_session(session)
    return "portable_connectors_enabled" in settings.model_fields_set and not settings.portable_connectors_enabled


async def save_settings_in_session(session: DatabaseSession, settings: SystemSettings) -> None:
    await session.upsert(
        SYSTEM_SETTINGS_TABLE,
        UpsertCommand(
            key=SystemSettingsKey(singleton=_SINGLETON),
            row=SystemSettingsRow(singleton=_SINGLETON, settings=settings),
        ),
    )


def _validate_settings_overrides(overrides: dict[str, object]) -> SystemSettings:
    try:
        return SystemSettings.model_validate(overrides)
    except ValidationError:
        failure = SettingsStorageUnavailable()
    raise failure from None


class DatabaseSystemSettingsStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read(self) -> SystemSettings | SettingsNotConfigured:
        try:
            async with self._database.read_session() as session:
                settings = await read_settings_in_session(session)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return settings if settings.model_fields_set else SettingsNotConfigured.UNSET
        raise failure from None

    async def update(
        self, command: UpdateSystemSettings | UpdatePortableConnectorSettings | UpdateMcpFilesystemSettings
    ) -> SystemSettings:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                settings = await read_settings_in_session(session)
                overrides = settings.model_dump(exclude_unset=True)
                overrides.update(command.model_dump(exclude_unset=True))
                updated = _validate_settings_overrides(overrides)
                await save_settings_in_session(session, updated)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return updated
        raise failure from None

    async def reset_mcp_file_deletion_approval(self) -> None:
        try:
            async with self._database.session(
                mode=TransactionMode.SERIALIZED_WRITE
            ) as session:
                row = await _read_settings_row(session)
                if row is None:
                    return
                remaining = row.settings.model_dump(
                    exclude_unset=True,
                    exclude={"require_mcp_file_deletion_approval"},
                )
                if remaining:
                    await save_settings_in_session(session, _validate_settings_overrides(remaining))
                    return
                await session.delete(
                    SYSTEM_SETTINGS_TABLE,
                    DeleteQuery(Equals(SYSTEM_SETTINGS_KEY, _SINGLETON)),
                )
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = SettingsStorageUnavailable()
        else:
            return
        raise failure from None
