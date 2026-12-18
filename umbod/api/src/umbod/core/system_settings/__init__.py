from umbod.core.persistence import Database

from .errors import (
    InvalidSettingsOperation,
    SettingsPermissionDenied,
    SettingsRevisionConflict,
    SettingsStorageUnavailable,
)
from .models import (
    EffectiveFilesystemSettings,
    NamespaceSnapshot,
    ResetSetting,
    SetSetting,
    SettingsNamespace,
    SettingsSource,
    SystemSettings,
    UpdateMcpFilesystemSettings,
    UpdatePortableConnectorSettings,
    UpdateSystemSettings,
)
from .ports import SettingsNotConfigured, SystemSettingsReader, SystemSettingsWriter
from .service import SystemSettingsService
from .store import DatabaseSystemSettingsStore

__all__ = [
    "EffectiveFilesystemSettings",
    "InvalidSettingsOperation",
    "NamespaceSnapshot",
    "ResetSetting",
    "SetSetting",
    "SettingsNamespace",
    "SettingsNotConfigured",
    "SettingsRevisionConflict",
    "SettingsPermissionDenied",
    "SettingsSource",
    "SettingsStorageUnavailable",
    "SystemSettings",
    "SystemSettingsReader",
    "SystemSettingsService",
    "SystemSettingsWriter",
    "UpdateMcpFilesystemSettings",
    "UpdatePortableConnectorSettings",
    "UpdateSystemSettings",
    "create_system_settings_service",
    "create_system_settings_service_with_defaults",
]


class _UnconfiguredDefaults:
    async def read(self) -> SettingsNotConfigured:
        return SettingsNotConfigured.UNSET


def create_system_settings_service(database: Database) -> SystemSettingsService:
    return create_system_settings_service_with_defaults(
        database,
        defaults=_UnconfiguredDefaults(),
    )


def create_system_settings_service_with_defaults(
    database: Database,
    *,
    defaults: SystemSettingsReader,
) -> SystemSettingsService:
    store = DatabaseSystemSettingsStore(database)
    return SystemSettingsService(overrides=store, writer=store, defaults=defaults)
