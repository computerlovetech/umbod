from pathlib import Path

import aiosqlite
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.system_settings import read_raw_settings
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings import (
    SettingsSource,
    UpdatePortableConnectorSettings,
    UpdateSystemSettings,
    create_system_settings_service,
)
from umbod.core.system_settings.errors import SettingsStorageUnavailable
from umbod.core.system_settings.provider_exposure import ExposureStore, save_exposure_state
from umbod.core.tool_exposure import Exposure, ExposureDefaults, ExposureState, ProviderExposure

_ADMINISTRATOR = "administrator"


@pytest.mark.asyncio
async def test_sqlite_preserves_exposure_revision_and_group_policy_after_restart(tmp_path: Path) -> None:
    database_path = tmp_path / "system-settings.sqlite"
    key = "internal:filesystem"
    state = ExposureState(
        revision=9,
        policy=ProviderExposure(mode="code_mode", groups={"staff": Exposure(mode="deferred")}),
    )
    initial = await prepared_sqlite_runtime(database_path)
    try:
        async with initial.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await save_exposure_state(session, key, state)
    finally:
        await initial.shutdown()

    reopened = await prepared_sqlite_runtime(database_path)
    try:
        assert await ExposureStore(reopened.database, ExposureDefaults(mode="code_mode")).get(key) == state
        assert await ExposureStore(reopened.database, ExposureDefaults()).get(key) == state.for_deployment("direct", direct_only=False)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_sqlite_persists_settings_after_runtime_reopens(tmp_path: Path) -> None:
    database_path = tmp_path / "system-settings.sqlite"
    initial = await prepared_sqlite_runtime(database_path)
    try:
        await create_system_settings_service(initial.database).update_settings(
            _ADMINISTRATOR,
            UpdateSystemSettings(require_mcp_file_deletion_approval=False),
        )
    finally:
        await initial.shutdown()

    reopened = await prepared_sqlite_runtime(database_path)
    try:
        service = create_system_settings_service(reopened.database)
        assert await service.requires_mcp_file_deletion_approval() is False
        await service.reset_mcp_file_deletion_approval(_ADMINISTRATOR)
    finally:
        await reopened.shutdown()

    after_reset = await prepared_sqlite_runtime(database_path)
    try:
        service = create_system_settings_service(after_reset.database)
        settings = await service.get_effective_settings(_ADMINISTRATOR)
        assert settings.source is SettingsSource.BUILT_IN_DEFAULT
        assert settings.settings.require_mcp_file_deletion_approval is True
    finally:
        await after_reset.shutdown()


@pytest.mark.asyncio
async def test_sqlite_reset_reports_invalid_utf8_as_sanitized_storage_failure(tmp_path: Path) -> None:
    database_path = tmp_path / "system-settings.sqlite"
    runtime = await prepared_sqlite_runtime(database_path)
    try:
        async with aiosqlite.connect(database_path) as connection:
            await connection.execute(
                "INSERT INTO system_settings (singleton, settings) VALUES (1, CAST(? AS TEXT))",
                (b"private stored data\xff",),
            )
            await connection.commit()

        service = create_system_settings_service(runtime.database)
        with pytest.raises(SettingsStorageUnavailable, match=r"^System settings storage is unavailable$") as failure:
            await service.reset_mcp_file_deletion_approval(_ADMINISTRATOR)
        assert failure.value.__context__ is failure.value.__cause__ is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_sqlite_persists_explicit_portable_flag_after_runtime_reopens(
    tmp_path: Path, enabled: bool
) -> None:
    database_path = tmp_path / "system-settings.sqlite"
    initial = await prepared_sqlite_runtime(database_path)
    try:
        await create_system_settings_service(
            initial.database
        ).set_portable_connectors_enabled(
            _ADMINISTRATOR,
            UpdatePortableConnectorSettings(portable_connectors_enabled=enabled),
        )
    finally:
        await initial.shutdown()

    reopened = await prepared_sqlite_runtime(database_path)
    try:
        service = create_system_settings_service(reopened.database)
        assert await service.get_portable_connectors_enabled(_ADMINISTRATOR) is enabled
        assert await read_raw_settings(reopened.database) == [
            {"portable_connectors_enabled": enabled}
        ]
    finally:
        await reopened.shutdown()
