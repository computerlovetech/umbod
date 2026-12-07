from asyncio import CancelledError
from functools import partial
from typing import Never

import pytest

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings import (
    SettingsNotConfigured,
    SettingsSource,
    SettingsStorageUnavailable,
)
from umbod.core.system_settings.provider_group_mappings import (
    MappingsSaved,
    ProviderGroupMapping,
    ProviderGroupMappings,
    ProviderGroupMappingsService,
    UnregisteredMappingGroups,
    create_provider_group_mappings_service,
)

_ADMINISTRATOR = "administrator"
_GROUP_ID = "team"
_RULE = ProviderGroupMapping(
    external_value="staff",
    group_id=_GROUP_ID,
)


class MemoryMappings:
    def __init__(self, settings: ProviderGroupMappings | SettingsNotConfigured) -> None:
        self._settings = settings

    async def read(self) -> ProviderGroupMappings | SettingsNotConfigured:
        return self._settings

    async def replace(self, mappings: ProviderGroupMappings) -> MappingsSaved | UnregisteredMappingGroups:
        self._settings = mappings
        return MappingsSaved()

    async def reset(self) -> None:
        self._settings = SettingsNotConfigured.UNSET


class UnavailableMappings(MemoryMappings):
    async def read(self) -> ProviderGroupMappings:
        raise SettingsStorageUnavailable()


@pytest.mark.asyncio
@pytest.mark.parametrize("mappings", [(), (_RULE,)])
async def test_save_and_idempotent_reset(mappings: ProviderGroupMappings) -> None:
    service = ProviderGroupMappingsService(MemoryMappings(SettingsNotConfigured.UNSET))
    initial = await service.get(_ADMINISTRATOR)
    assert initial.mappings == ()
    assert initial.source is SettingsSource.BUILT_IN_DEFAULT

    saved = await service.replace(_ADMINISTRATOR, mappings)
    assert not isinstance(saved, UnregisteredMappingGroups)
    assert saved.mappings == mappings
    assert saved.source is SettingsSource.ADMIN_OVERRIDE
    assert await service.get(_ADMINISTRATOR) == saved

    assert await service.reset(_ADMINISTRATOR) == initial
    assert await service.reset(_ADMINISTRATOR) == initial
    assert await service.get(_ADMINISTRATOR) == initial


@pytest.mark.asyncio
async def test_storage_failure_is_not_an_unset_override() -> None:
    service = ProviderGroupMappingsService(UnavailableMappings(SettingsNotConfigured.UNSET))
    with pytest.raises(SettingsStorageUnavailable):
        await service.get(_ADMINISTRATOR)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["get", "replace", "reset"])
@pytest.mark.parametrize("failure_type", [OSError, CancelledError])
async def test_storage_boundary_propagates_unexpected_failures_and_cancellation(
    operation: str,
    failure_type: type[BaseException],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = create_inmemory_runtime()
    service = create_provider_group_mappings_service(runtime.database)
    invoke = {
        "get": partial(service.get, _ADMINISTRATOR),
        "replace": partial(service.replace, _ADMINISTRATOR, ()),
        "reset": partial(service.reset, _ADMINISTRATOR),
    }[operation]
    failure = failure_type("injected failure")

    def fail_read() -> Never:
        raise failure

    def fail_write(*, mode: TransactionMode) -> Never:
        raise failure

    monkeypatch.setattr(runtime.database, "read_session", fail_read)
    monkeypatch.setattr(runtime.database, "session", fail_write)

    with pytest.raises(failure_type) as raised:
        await invoke()
    assert raised.value is failure
