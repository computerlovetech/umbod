from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from tests.support.system_settings import read_raw_settings, save_raw_settings
from umbod.config import AppConfig
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceOperationError,
    TransactionMode,
)
from umbod.core.system_settings import (
    SettingsSource,
    SettingsStorageUnavailable,
    UpdateSdkConnectorSettings,
    create_system_settings_service,
    create_system_settings_service_with_defaults,
)

_ADMINISTRATOR = "administrator"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [{}, {"require_mcp_file_deletion_approval": False}])
async def test_legacy_documents_default_to_off_without_write(
    database: Database, legacy: dict[str, bool]
) -> None:
    await save_raw_settings(database, legacy)

    service = create_system_settings_service(database)
    assert await service.get_sdk_connectors_enabled(_ADMINISTRATOR) is False
    assert await read_raw_settings(database) == [legacy]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [{}, {"mcp_filesystem_enabled": False}])
async def test_local_default_does_not_replace_a_saved_override_or_approval_default(
    database: Database, legacy: dict[str, bool],
) -> None:
    await save_raw_settings(database, legacy)
    config = AppConfig()
    defaults = ConfiguredSystemSettingsDefaults(config)
    service = create_system_settings_service_with_defaults(database, defaults=defaults)

    assert await service.get_sdk_connectors_enabled(_ADMINISTRATOR) is True
    approval = await service.get_effective_settings(_ADMINISTRATOR)
    assert approval.settings.require_mcp_file_deletion_approval is True
    assert approval.source is SettingsSource.BUILT_IN_DEFAULT
    assert await read_raw_settings(database) == [legacy]

    await service.set_sdk_connectors_enabled(
        _ADMINISTRATOR, UpdateSdkConnectorSettings(sdk_connectors_enabled=False),
    )
    restarted = create_system_settings_service_with_defaults(database, defaults=defaults)
    assert await restarted.get_sdk_connectors_enabled(_ADMINISTRATOR) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("section, mismatch", [
    ("runtime", {"profile": "production"}),
    ("runtime", {"auth": "none"}),
    ("runtime", {"auth": "auth0"}),
    ("admin_authentication", {"mode": "jwt"}),
    ("mcp", {"auth_mode": "oidc"}),
    ("mcp", {"auth_mode": "none"}),
])
async def test_local_sdk_default_requires_consistent_simulation(
    database: Database, section: str, mismatch: dict[str, str],
) -> None:
    config = AppConfig()
    settings = config.model_copy(update={section: getattr(config, section).model_copy(update=mismatch)})
    service = create_system_settings_service_with_defaults(
        database, defaults=ConfiguredSystemSettingsDefaults(settings),
    )
    assert await service.read_sdk_connectors_enabled() is False


@pytest.mark.asyncio
async def test_draft_policy_reads_current_flag_without_administrator_role(
    database: Database,
) -> None:
    controller = create_system_settings_service(database)
    policy = create_system_settings_service(database)

    assert await policy.read_sdk_connectors_enabled() is False

    for enabled in (True, False):
        await controller.set_sdk_connectors_enabled(
            _ADMINISTRATOR,
            UpdateSdkConnectorSettings(sdk_connectors_enabled=enabled),
        )
        assert await policy.read_sdk_connectors_enabled() is enabled


@pytest.mark.asyncio
async def test_unreadable_draft_setting_is_not_reported_as_disabled(database: Database) -> None:
    await save_raw_settings(database, {"sdk_connectors_enabled": "true"})
    service = create_system_settings_service(database)

    with pytest.raises(SettingsStorageUnavailable):
        await service.read_sdk_connectors_enabled()
    with pytest.raises(SettingsStorageUnavailable):
        await service.get_sdk_connectors_enabled(_ADMINISTRATOR)


@pytest.mark.asyncio
async def test_filesystem_settings_results_describe_only_approval(
    database: Database,
) -> None:
    service = create_system_settings_service(database)
    await service.set_sdk_connectors_enabled(
        _ADMINISTRATOR,
        UpdateSdkConnectorSettings(sdk_connectors_enabled=True),
    )

    current = await service.get_settings(_ADMINISTRATOR)
    reset = await service.reset_mcp_file_deletion_approval(_ADMINISTRATOR)

    assert current.model_dump() == {"require_mcp_file_deletion_approval": True}
    assert reset.settings == current
    assert await service.get_sdk_connectors_enabled(_ADMINISTRATOR) is True


@pytest.mark.asyncio
async def test_failed_flag_update_does_not_report_success_or_change_stored_value(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = create_system_settings_service(database)
    await service.set_sdk_connectors_enabled(
        _ADMINISTRATOR,
        UpdateSdkConnectorSettings(sdk_connectors_enabled=False),
    )
    original_session = database.session

    @asynccontextmanager
    async def interrupt_write(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        assert mode is TransactionMode.SERIALIZED_WRITE
        async with original_session(mode=mode) as session:
            yield session
            raise PersistenceOperationError()

    monkeypatch.setattr(database, "session", interrupt_write)

    with pytest.raises(SettingsStorageUnavailable):
        await service.set_sdk_connectors_enabled(
            _ADMINISTRATOR,
            UpdateSdkConnectorSettings(sdk_connectors_enabled=True),
        )

    assert await service.get_sdk_connectors_enabled(_ADMINISTRATOR) is False
    assert await read_raw_settings(database) == [{"sdk_connectors_enabled": False}]
