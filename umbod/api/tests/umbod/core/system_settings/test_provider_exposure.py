import pytest
from pydantic import ValidationError

from tests.support.system_settings import read_raw_settings, save_raw_settings
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings import (
    ResetSetting,
    SetSetting,
    SettingsNamespace,
    create_system_settings_service,
)
from umbod.core.system_settings.provider_exposure import (
    ExposureRejection,
    ExposureStore,
    InternalExposureSettings,
    prepare_exposure,
    read_exposure_state,
    read_provider_exposure,
    save_exposure_state,
)
from umbod.core.tool_exposure import Exposure, ExposureDefaults, ExposureState, InternalProvider, ProviderExposure

pytestmark = pytest.mark.asyncio

_KEY = "connector:calendar"


async def test_missing_exposure_defaults_to_direct_without_writing_settings(database: Database) -> None:
    assert await ExposureStore(database, ExposureDefaults()).get(_KEY) == ExposureState.direct()
    assert await read_provider_exposure(database) == {}
    assert await read_raw_settings(database) == []


async def test_deployment_default_replaces_legacy_modes_but_preserves_group_overrides(database: Database) -> None:
    legacy = {"revision": 6, "policy": {"mode": "code_mode", "groups": {"staff": {"mode": "direct"}}}}
    await save_raw_settings(database, {"provider_exposure": {_KEY: legacy, "internal:filesystem": legacy}})
    configured = ExposureStore(database, ExposureDefaults(mode="deferred"))
    current = await configured.get(_KEY)
    assert current.revision == 6
    assert current.policy == ProviderExposure(mode="deferred", groups={"staff": Exposure(mode="direct")})
    assert await InternalExposureSettings(database, "deferred").read("filesystem") == current
    assert (await ExposureStore(database, ExposureDefaults()).get(_KEY)).policy.mode == "direct"
    assert (await configured.get("connector:new")).policy.mode == "deferred"
    assert (await read_provider_exposure(database))[_KEY].groups == current.policy.groups
    upload = current.for_deployment("deferred", direct_only=True)
    assert upload.policy == ProviderExposure(groups={"staff": Exposure(mode="direct")})


async def test_invalid_key_cannot_corrupt_shared_settings(database: Database) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        with pytest.raises(ValidationError):
            await save_exposure_state(session, "connector:*", ExposureState.direct())
    assert await read_raw_settings(database) == []
    assert await DatabaseEventStream(database).list_after(0, 1) == []


async def test_group_only_policy_roundtrips_with_a_metadata_free_event(database: Database) -> None:
    state = ExposureState(revision=7, policy=ProviderExposure(mode="direct", groups={"staff": Exposure(mode="code_mode")}))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, _KEY, state)
        assert await read_exposure_state(session, _KEY, "direct") == state

    assert await ExposureStore(database, ExposureDefaults()).get(_KEY) == state
    assert await read_provider_exposure(database) == {_KEY: state.policy}
    (change,) = await DatabaseEventStream(database).list_after(0, 2)
    assert change.event.event_type == "mcp.provider_exposure.changed"
    assert change.event.subject == "provider-exposure"
    assert change.event.metadata == {}


async def test_stale_group_rules_are_pruned_on_edit_but_cannot_be_modified(database: Database) -> None:
    stale = {"removed": Exposure(mode="code_mode")}
    state = ExposureState(revision=1, policy=ProviderExposure(groups=stale))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, _KEY, state)
        changed = ProviderExposure(groups={"removed": Exposure(mode="direct")})
        rejected = await prepare_exposure(session, _KEY, 1, changed, "direct")
        assert isinstance(rejected, ExposureRejection)
        assert rejected.code == "unknown_group"
        edited = ProviderExposure(mode="deferred", groups=stale)
        prepared = await prepare_exposure(session, _KEY, 1, edited, "deferred")
        assert prepared == ExposureState(revision=2, policy=ProviderExposure(mode="deferred"))


_PROVIDERS: tuple[InternalProvider, ...] = ("filesystem", "agent-behaviour", "administrator", "sdk-authoring")


@pytest.mark.parametrize("provider", _PROVIDERS)
async def test_internal_tool_exposure_is_independent_and_revisioned(database: Database, provider: InternalProvider) -> None:
    await create_group_management(database).register_group(RegisterGroup(group_id="staff"))
    settings = InternalExposureSettings(database, "direct")
    initial = ExposureState.direct()
    assert await settings.read(provider) == initial

    policy = ProviderExposure(groups={"staff": Exposure(mode="deferred")})
    saved = ExposureState(revision=1, policy=policy)
    assert await settings.update(provider, 0, policy, group_instance="all") == saved
    assert await settings.read(provider) == saved
    for other in _PROVIDERS:
        if other != provider:
            assert await settings.read(other) == initial

    assert await settings.update(provider, 1, policy, group_instance="all") == saved
    reset = ExposureState(revision=2, policy=initial.policy)
    assert await settings.update(provider, 1, initial.policy, group_instance="all") == reset
    assert await settings.read(provider) == reset


async def test_direct_reset_keeps_revision_and_other_provider_policy(database: Database) -> None:
    other = "internal:filesystem"
    code_mode = ExposureState(revision=1, policy=ProviderExposure(groups={"staff": Exposure(mode="code_mode")}))
    reset = ExposureState(revision=2, policy=ProviderExposure(mode="direct"))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, _KEY, code_mode)
        await save_exposure_state(session, other, code_mode)
        await save_exposure_state(session, _KEY, reset)

    assert await ExposureStore(database, ExposureDefaults()).get(_KEY) == reset
    assert await read_provider_exposure(database) == {other: code_mode.policy}


async def test_exposure_and_independent_overrides_remain_sparse_across_updates(database: Database) -> None:
    service = create_system_settings_service(database)
    actor = "administrator"
    namespace = SettingsNamespace.FILESYSTEM
    key = "require_mcp_file_deletion_approval"
    initial = await service.get_namespace(actor, namespace)
    sdk = await service.get_namespace(actor, SettingsNamespace.SDK_CONNECTORS)
    await service.patch_namespace(
        actor, sdk.namespace, sdk.revision, (SetSetting(key="enabled", value=False),)
    )
    state = ExposureState(revision=3, policy=ProviderExposure(mode="deferred"))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await save_exposure_state(session, _KEY, state)
    saved = await service.patch_namespace(
        actor, namespace, initial.revision, (SetSetting(key=key, value=False),)
    )
    restored = await service.patch_namespace(
        actor, namespace, saved.revision, (ResetSetting(key=key),)
    )
    assert restored == initial

    assert await read_raw_settings(database) == [{
        "sdk_connectors_enabled": False,
        "provider_exposure": {_KEY: {"revision": 3, "policy": {"groups": {}}}},
    }]


async def test_rollback_discards_both_policy_and_event(database: Database) -> None:
    state = ExposureState(revision=1, policy=ProviderExposure(mode="code_mode"))

    async def abort_update() -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await save_exposure_state(session, _KEY, state)
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        await abort_update()

    assert await ExposureStore(database, ExposureDefaults()).get(_KEY) == ExposureState.direct()
    assert await DatabaseEventStream(database).list_after(0, 1) == []
