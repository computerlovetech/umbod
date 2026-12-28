import asyncio

import pytest
from pydantic import ValidationError

from tests.support.system_settings import read_raw_settings, save_raw_settings
from umbod.config import AppConfig
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings import (
    InvalidSettingsOperation,
    NamespaceSnapshot,
    ResetSetting,
    SetSetting,
    SettingsNamespace,
    SettingsPermissionDenied,
    SettingsRevisionConflict,
    SettingsSource,
    SettingsStorageUnavailable,
    SystemSettingsService,
    create_system_settings_service,
    create_system_settings_service_with_defaults,
)
from umbod.core.system_settings.store import sdk_authoring_disabled_in_session

pytestmark = pytest.mark.asyncio

_ADMIN = "administrator"
_APPROVAL = "require_mcp_file_deletion_approval"
_FILESYSTEM = SettingsNamespace.FILESYSTEM
_MCP = SettingsNamespace.FILESYSTEM_MCP
_SDK = SettingsNamespace.SDK_CONNECTORS


def _configured(database: Database, approval: bool) -> SystemSettingsService:
    config = AppConfig()
    config.filesystem.require_mcp_file_deletion_approval = approval
    config.mcp.packaged_local_mode = True
    return create_system_settings_service_with_defaults(
        database, defaults=ConfiguredSystemSettingsDefaults(config)
    )


@pytest.mark.parametrize(
    ("namespace", "expected"),
    [
        (_FILESYSTEM, (_APPROVAL, True, ("set", "reset"))),
        (_MCP, ("enabled", True, ("set",))),
        (_SDK, ("enabled", False, ("set",))),
    ],
)
async def test_registered_settings_read_without_materializing_defaults(
    database: Database,
    namespace: SettingsNamespace,
    expected: tuple[str, bool, tuple[str, ...]],
) -> None:
    service = create_system_settings_service(database)
    snapshot = await service.get_namespace(_ADMIN, namespace)

    assert snapshot.namespace is namespace
    (setting,) = snapshot.settings
    assert (setting.key, setting.value, setting.available_actions) == expected
    assert setting.source is SettingsSource.BUILT_IN_DEFAULT
    assert await read_raw_settings(database) == []


async def test_equal_override_changes_revision_until_idempotent_reset(database: Database) -> None:
    service = _configured(database, approval=False)
    initial = await service.get_namespace(_ADMIN, _FILESYSTEM)
    assert initial.settings[0].value is False
    assert initial.settings[0].source is SettingsSource.DEPLOYMENT_DEFAULT

    saved = await service.patch_namespace(
        _ADMIN, _FILESYSTEM, initial.revision, (SetSetting(key=_APPROVAL, value=False),)
    )
    assert saved.revision != initial.revision
    assert saved.settings[0].value is False
    assert saved.settings[0].source is SettingsSource.ADMIN_OVERRIDE
    assert await read_raw_settings(database) == [{_APPROVAL: False}]

    reset = (ResetSetting(key=_APPROVAL),)
    restored = await service.patch_namespace(_ADMIN, _FILESYSTEM, saved.revision, reset)
    assert restored == initial
    assert await service.patch_namespace(_ADMIN, _FILESYSTEM, restored.revision, reset) == initial
    assert await read_raw_settings(database) == []


@pytest.mark.parametrize(
    "operations",
    [
        (),
        (SetSetting(key="enabled", value=True), ResetSetting(key="enabled")),
        (SetSetting(key="enabled", value=True), SetSetting(key="enabled", value=False)),
        (SetSetting(key="enabled", value=True), SetSetting(key=_APPROVAL, value=False)),
        (SetSetting(key="provider_exposure", value=True),),
        (ResetSetting(key="enabled"),),
    ],
)
async def test_invalid_operation_batch_is_rejected_as_a_unit(
    database: Database, operations: tuple[SetSetting | ResetSetting, ...]
) -> None:
    service = create_system_settings_service(database)
    snapshot = await service.get_namespace(_ADMIN, _SDK)
    with pytest.raises(InvalidSettingsOperation):
        await service.patch_namespace(_ADMIN, _SDK, snapshot.revision, operations)
    assert await read_raw_settings(database) == []


@pytest.mark.parametrize("operations", [
    pytest.param((SetSetting(key=_APPROVAL, value=True), ResetSetting(key=_APPROVAL)), id="duplicate-key"),
    pytest.param((SetSetting(key=_APPROVAL, value=True), SetSetting(key="private-key", value=True)), id="unknown-key"),
    pytest.param((SetSetting(key="enabled", value=True),), id="other-namespace-key"),
])
async def test_invalid_filesystem_operations_preserve_override(
    database: Database, operations: tuple[SetSetting | ResetSetting, ...],
) -> None:
    service = create_system_settings_service(database)
    initial = await service.get_namespace(_ADMIN, _FILESYSTEM)
    saved = await service.patch_namespace(
        _ADMIN, _FILESYSTEM, initial.revision, (SetSetting(key=_APPROVAL, value=False),)
    )

    with pytest.raises(InvalidSettingsOperation):
        await service.patch_namespace(_ADMIN, _FILESYSTEM, saved.revision, operations)

    assert await service.get_namespace(_ADMIN, _FILESYSTEM) == saved


async def test_commands_require_strict_values_and_nonempty_revision(database: Database) -> None:
    with pytest.raises(ValidationError):
        SetSetting.model_validate({"key": "enabled", "value": 1})
    with pytest.raises(ValidationError):
        ResetSetting.model_validate({"key": _APPROVAL, "value": False})
    service = create_system_settings_service(database)
    with pytest.raises(InvalidSettingsOperation):
        await service.patch_namespace(_ADMIN, _FILESYSTEM, "", (ResetSetting(key=_APPROVAL),))


async def test_namespace_authorization_precedes_validation_and_io(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reject_session(*, mode: TransactionMode = TransactionMode.SERIALIZED_WRITE) -> None:
        pytest.fail("Unauthorized operation opened a session")

    monkeypatch.setattr(database, "read_session", reject_session)
    monkeypatch.setattr(database, "session", reject_session)
    service = create_system_settings_service(database)
    for namespace in SettingsNamespace:
        with pytest.raises(SettingsPermissionDenied):
            await service.get_namespace("member", namespace)
        with pytest.raises(SettingsPermissionDenied):
            await service.patch_namespace("member", namespace, "", ())


async def test_competing_changes_commit_exactly_one_snapshot(database: Database) -> None:
    first = create_system_settings_service(database)
    second = create_system_settings_service(database)
    original = await first.get_namespace(_ADMIN, _FILESYSTEM)

    async def save(service: SystemSettingsService, value: bool) -> NamespaceSnapshot:
        return await service.patch_namespace(
            _ADMIN, _FILESYSTEM, original.revision, (SetSetting(key=_APPROVAL, value=value),)
        )

    results = await asyncio.gather(save(first, True), save(second, False), return_exceptions=True)
    (committed,) = [item for item in results if isinstance(item, NamespaceSnapshot)]
    assert sum(isinstance(item, SettingsRevisionConflict) for item in results) == 1
    assert committed == await first.get_namespace(_ADMIN, _FILESYSTEM)
    assert committed.settings[0].value is (results[0] is committed)
    assert committed.settings[0].source is SettingsSource.ADMIN_OVERRIDE


async def test_changed_fallback_value_or_source_invalidates_even_overridden_revision(
    database: Database,
) -> None:
    service = _configured(database, approval=True)
    await save_raw_settings(database, {_APPROVAL: False})
    saved = await service.get_namespace(_ADMIN, _FILESYSTEM)
    for changed in (_configured(database, approval=False), create_system_settings_service(database)):
        with pytest.raises(SettingsRevisionConflict):
            await changed.patch_namespace(
                _ADMIN, _FILESYSTEM, saved.revision, (ResetSetting(key=_APPROVAL),)
            )
    assert await read_raw_settings(database) == [{_APPROVAL: False}]


async def test_independent_revisions_survive_concurrent_runtime_gate_edits(database: Database) -> None:
    service = _configured(database, approval=False)
    sdk = await service.get_namespace(_ADMIN, _SDK)
    mcp = await service.get_namespace(_ADMIN, _MCP)
    assert sdk.settings[0].value is True
    assert sdk.settings[0].source is SettingsSource.DEPLOYMENT_DEFAULT
    assert mcp.settings[0].source is SettingsSource.BUILT_IN_DEFAULT
    disable = (SetSetting(key="enabled", value=False),)
    with pytest.raises(SettingsRevisionConflict):
        await service.patch_namespace(_ADMIN, _MCP, sdk.revision, disable)

    results = await asyncio.gather(
        service.patch_namespace(_ADMIN, _MCP, mcp.revision, disable),
        service.patch_namespace(_ADMIN, _SDK, sdk.revision, disable),
    )
    for result in results:
        assert result == await service.get_namespace(_ADMIN, result.namespace)
        assert result.settings[0].source is SettingsSource.ADMIN_OVERRIDE
    assert await service.read_mcp_filesystem_enabled() is False
    assert await service.read_sdk_connectors_enabled() is False
    async with database.read_session() as session:
        assert await sdk_authoring_disabled_in_session(session)


@pytest.mark.parametrize(("deployment_value", "expected_source"), [
    (None, SettingsSource.BUILT_IN_DEFAULT),
    (False, SettingsSource.DEPLOYMENT_DEFAULT),
])
async def test_sdk_only_row_preserves_approval_fallback_after_save_and_reset(
    database: Database, deployment_value: bool | None, expected_source: SettingsSource,
) -> None:
    config = AppConfig()
    config.filesystem.require_mcp_file_deletion_approval = deployment_value
    service = create_system_settings_service_with_defaults(database, defaults=ConfiguredSystemSettingsDefaults(config))
    fallback = await service.get_namespace(_ADMIN, _FILESYSTEM)
    assert fallback.settings[0].value is (deployment_value is None)
    assert fallback.settings[0].source is expected_source

    sdk = await service.get_namespace(_ADMIN, _SDK)
    enabled = await service.patch_namespace(_ADMIN, _SDK, sdk.revision, (SetSetting(key="enabled", value=True),))
    assert enabled.settings[0].value is True
    assert enabled.settings[0].source is SettingsSource.ADMIN_OVERRIDE
    assert await service.get_namespace(_ADMIN, _FILESYSTEM) == fallback

    override = await service.patch_namespace(
        _ADMIN, _FILESYSTEM, fallback.revision, (SetSetting(key=_APPROVAL, value=not fallback.settings[0].value),),
    )
    assert override.settings[0].value is not fallback.settings[0].value
    assert override.settings[0].source is SettingsSource.ADMIN_OVERRIDE
    assert await service.get_namespace(_ADMIN, _SDK) == enabled

    reset = await service.patch_namespace(_ADMIN, _FILESYSTEM, override.revision, (ResetSetting(key=_APPROVAL),))
    assert reset == fallback
    assert await service.get_namespace(_ADMIN, _FILESYSTEM) == fallback
    assert await service.get_namespace(_ADMIN, _SDK) == enabled


@pytest.mark.parametrize("operation", [ResetSetting(key=_APPROVAL), SetSetting(key=_APPROVAL, value=False)])
async def test_corrupt_storage_rejects_namespace_reads_and_writes(
    database: Database, operation: ResetSetting | SetSetting,
) -> None:
    service = _configured(database, approval=False)
    saved = await service.get_namespace(_ADMIN, _FILESYSTEM)
    corrupt = {_APPROVAL: "false"}
    await save_raw_settings(database, corrupt)
    with pytest.raises(SettingsStorageUnavailable):
        await service.get_namespace(_ADMIN, _FILESYSTEM)
    with pytest.raises(SettingsStorageUnavailable):
        await service.patch_namespace(
            _ADMIN, _FILESYSTEM, saved.revision, (operation,)
        )
    assert await read_raw_settings(database) == [corrupt]
    assert await service.requires_mcp_file_deletion_approval() is True
