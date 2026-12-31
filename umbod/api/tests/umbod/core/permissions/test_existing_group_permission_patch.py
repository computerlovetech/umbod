from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions
from tests.support.explicit_group_grants import register_group_instance
from tests.support.messaging import reject_database_event_appends
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.system_settings.group_exposure import GroupExposureService, GroupProviderChange
from tests.support.groups import delete_group
from umbod.core.groups import GroupDeleted
from umbod.core.groups import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.permissions import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
    ConnectorPermissionPatchFailure,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
)
from umbod.core.permissions.domain import GroupExposureUpdate
from umbod.core.system_settings.provider_exposure import ExposureStore, InternalExposureSettings
from umbod.core.tool_exposure import ExposureDefaults, Exposure, ExposureState, ProviderExposure
from umbod.core.permissions.factories import (
    create_existing_group_permission_patcher,
    create_group_permission_store,
)
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    PersistenceOperationError,
    TransactionMode,
)

pytestmark = pytest.mark.asyncio

_GROUP = RegisterGroup(group_id="readers")
_TOOL = ConnectorCapabilityRef("workspace", "tool", "search")
_GRANT = ConnectorPermissionPatch(
    (ConnectorPermissionUpdate(_TOOL.connector_id, "enabled"),),
    (CapabilityPermissionUpdate(_TOOL, "enabled"),),
)

_REVOKE = ConnectorPermissionPatch(
    (ConnectorPermissionUpdate(_TOOL.connector_id, "disabled"),),
    (CapabilityPermissionUpdate(_TOOL, "disabled"),),
)


class _Catalog:
    def __init__(
        self,
        connectors: tuple[str, ...],
        capabilities: tuple[ConnectorCapabilityRef, ...],
    ) -> None:
        self._connectors = connectors
        self._capabilities = capabilities

    async def has_connector(self, connector_id: str) -> bool:
        return connector_id in self._connectors

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        return capability in self._capabilities


class _CatalogWithCheck(_Catalog):
    def __init__(self, check: Callable[[], Awaitable[None]]) -> None:
        super().__init__((_TOOL.connector_id,), (_TOOL,))
        self._check = check

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        await self._check()
        return await super().has_capability(capability)


class _Notifier:
    def __init__(self) -> None:
        self.notifications = 0

    def permissions_changed(self) -> bool:
        self.notifications += 1
        return True


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def group(database: Database) -> GroupInstance:
    return await register_group_instance(database, _GROUP.group_id)


@pytest.mark.parametrize("recreate", (False, True), ids=("deleted", "recreated"))
async def test_patch_rejects_group_changed_during_eligibility_check(
    database: Database,
    group: GroupInstance,
    recreate: bool,
) -> None:
    groups = create_group_management(database)
    lookup = DatabaseGroupInstanceLookup(database)
    store = await create_group_permission_store(database)
    events = DatabaseEventStream(database)
    notifier = _Notifier()

    async def change_group() -> None:
        await delete_group(database, group.group_id)
        if recreate:
            await groups.register_group(_GROUP)

    patcher = create_existing_group_permission_patcher(
        database, _CatalogWithCheck(change_group), notifier,
    )
    assert (
        await patcher.patch_existing_group(group, _GRANT)
        == ConnectorPermissionPatchFailure.GROUP_INSTANCE_CHANGED
    )

    current = await lookup.find_group_instance(group.group_id)
    if recreate:
        assert current is not None and current != group
    else:
        assert current is None
    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), ()
    )
    assert (
        await events.list_after_types(0, 100, ("mcp.group_permission.changed",)) == []
    )
    assert notifier.notifications == 0


@pytest.mark.parametrize(
    ("connectors", "capabilities", "expected"),
    (
        ((), (_TOOL,), ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND),
        (
            (_TOOL.connector_id,),
            (),
            ConnectorPermissionPatchFailure.CONNECTOR_CAPABILITY_NOT_FOUND,
        ),
    ),
    ids=("ineligible-connector", "ineligible-capability"),
)
async def test_patch_rejects_entire_batch_if_an_enabled_target_is_ineligible(
    database: Database,
    group: GroupInstance,
    connectors: tuple[str, ...],
    capabilities: tuple[ConnectorCapabilityRef, ...],
    expected: ConnectorPermissionPatchFailure,
) -> None:
    store = await create_group_permission_store(database)
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog(connectors, capabilities), notifier,
    )

    assert await patcher.patch_existing_group(group, _GRANT) == expected

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), ()
    )
    assert await DatabaseEventStream(database).list_after(0, 100) == []
    assert notifier.notifications == 0


async def test_store_rejects_replacing_legacy_access_with_managed_wildcard(
    database: Database, group: GroupInstance,
) -> None:
    store = await create_group_permission_store(database)
    legacy = ConnectorPermissionUpdate("sdk:legacy", "enabled")
    await patch_group_permissions(database, group, ConnectorPermissionPatch((legacy,), ()))
    managed = sdk_permission_id(UUID(int=1))
    replacement = ConnectorPermissionPatch(
        (ConnectorPermissionUpdate(legacy.connector_id, "disabled"), ConnectorPermissionUpdate(managed, "enabled")),
        _GRANT.capabilities,
        (GroupExposureUpdate("workspace", 0, "deferred"),),
    )
    targets = await store.grant_targets(replacement)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)

    result = await store.write_existing_group_permissions(group, replacement, targets)

    assert result == ConnectorPermissionPatchFailure.UNSUPPORTED_RESOURCE_KIND
    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(group.group_id, ("sdk:legacy",), ())
    assert await ExposureStore(database, ExposureDefaults()).get("connector:workspace") == ExposureState.direct()
    assert await events.list_after(0, 100) == before


async def test_patch_rolls_back_earlier_grants_if_managed_target_has_disappeared(
    database: Database,
    group: GroupInstance,
) -> None:
    removed_id = sdk_permission_id(UUID(int=1))
    removed_tool = ConnectorCapabilityRef(removed_id, "tool", "search")
    patch = ConnectorPermissionPatch(
        _GRANT.connectors, (CapabilityPermissionUpdate(removed_tool, "enabled"),),
    )
    store = await create_group_permission_store(database)
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database,
        _Catalog((_TOOL.connector_id, removed_id), (removed_tool,)),
        notifier,
    )

    assert (
        await patcher.patch_existing_group(group, patch)
        == ConnectorPermissionPatchFailure.CONNECTOR_NOT_FOUND
    )

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), ()
    )
    assert await DatabaseEventStream(database).list_after(0, 100) == []
    assert notifier.notifications == 0


async def test_patch_revokes_targets_no_longer_in_catalog(
    database: Database,
    group: GroupInstance,
) -> None:
    store = await create_group_permission_store(database)
    await patch_group_permissions(database, group, _GRANT)
    patcher = create_existing_group_permission_patcher(
        database, _Catalog((), ()), _Notifier(),
    )

    assert await patcher.patch_existing_group(group, _REVOKE) == "applied"

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), ()
    )
    events = await DatabaseEventStream(database).list_after(0, 100)
    assert [entry.event.metadata["action"] for entry in events] == [
        "grant",
        "grant",
        "revoke",
        "revoke",
    ]


async def test_diff_update_shared_permissions_can_revoke_and_grant_tools(
    database: Database, group: GroupInstance,
) -> None:
    original = ConnectorCapabilityRef("shared", "tool", "read_0")
    replacement = ConnectorCapabilityRef("shared", "tool", "read_1")
    retained = ConnectorCapabilityRef("shared", "tool", "read_2")
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog(("shared",), (original, replacement, retained)), notifier,
    )
    initial = ConnectorPermissionPatch((), (
        CapabilityPermissionUpdate(original, "enabled"), CapabilityPermissionUpdate(retained, "enabled"),
    ))
    assert await patcher.patch_existing_group(group, initial) == "applied"
    store = await create_group_permission_store(database)
    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), (original, retained)
    )
    mixed = ConnectorPermissionPatch(
        (ConnectorPermissionUpdate("shared", "enabled"),),
        (
            CapabilityPermissionUpdate(replacement, "enabled"),
            CapabilityPermissionUpdate(original, "disabled"),
        ),
    )

    assert await patcher.patch_existing_group(group, mixed) == "applied"
    assert notifier.notifications == 2

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, ("shared",), (replacement, retained)
    )


async def test_repeated_patch_publishes_only_the_original_changes(
    database: Database,
    group: GroupInstance,
) -> None:
    store = await create_group_permission_store(database)
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database,
        _Catalog((_TOOL.connector_id,), (_TOOL,)),
        notifier,
    )

    assert await patcher.patch_existing_group(group, _GRANT) == "applied"
    assert await patcher.patch_existing_group(group, _GRANT) == "applied"

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id,
        (_TOOL.connector_id,),
        (_TOOL,),
    )
    events = await DatabaseEventStream(database).list_after(0, 100)
    assert [
        (entry.event.event_type, entry.event.metadata["target_kind"], entry.event.metadata["action"])
        for entry in events
    ] == [
        ("mcp.group_permission.changed", "connector", "grant"),
        ("mcp.group_permission.changed", "tool", "grant"),
    ]
    assert notifier.notifications == 1


async def test_stale_second_exposure_prevents_all_grants_exposures_and_events(
    database: Database, group: GroupInstance,
) -> None:
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog(("workspace", "other"), (_TOOL,)), notifier,
    )
    patch = ConnectorPermissionPatch(
        _GRANT.connectors, _GRANT.capabilities,
        (GroupExposureUpdate("workspace", 0, "deferred"), GroupExposureUpdate("other", 1, "inherit")),
    )

    assert await patcher.patch_existing_group(group, patch) == ConnectorPermissionPatchFailure.EXPOSURE_REVISION_CONFLICT

    store = await create_group_permission_store(database)
    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(group.group_id, (), ())
    assert await ExposureStore(database, ExposureDefaults()).get("connector:workspace") == ExposureState.direct()
    assert await DatabaseEventStream(database).list_after(0, 100) == []
    assert notifier.notifications == 0


async def test_deletion_removes_overrides_before_group_recreation_and_allows_other_groups_to_edit(
    database: Database, group: GroupInstance,
) -> None:
    groups = create_group_management(database)
    other = await register_group_instance(database, "other")
    admin = AdministratorPrincipal(memberships=("admins",))
    exposure = GroupExposureService(database, AdministratorAccess("admins"), "code_mode", registry=DEFAULT_TARGET_REGISTRY)
    assert await exposure.patch(admin, group, GroupProviderChange(
        provider_key="internal:filesystem", expected_revision=0, mode="direct",
    )) == "applied"
    assert await exposure.patch(admin, other, GroupProviderChange(
        provider_key="internal:filesystem", expected_revision=1, mode="deferred",
    )) == "applied"
    patcher = create_existing_group_permission_patcher(
        database, _Catalog(("workspace",), ()), _Notifier(),
    )
    original = ConnectorPermissionPatch((), (), (GroupExposureUpdate("workspace", 0, "deferred"),))
    assert await patcher.patch_existing_group(group, original) == "applied"

    assert await delete_group(database, group.group_id) == GroupDeleted()

    assert await InternalExposureSettings(database, "code_mode").read("filesystem") == ExposureState(
        revision=3, policy=ProviderExposure(mode="code_mode", groups={"other": Exposure(mode="deferred")}),
    )
    store = ExposureStore(database, ExposureDefaults())
    assert await store.get("connector:workspace") == ExposureState(revision=2, policy=ProviderExposure())
    events = await DatabaseEventStream(database).list_after_types(0, 100, ("mcp.provider_exposure.changed",))
    assert len(events) == 4
    edit = ConnectorPermissionPatch((), (), (GroupExposureUpdate("workspace", 2, "code_mode"),))
    assert await patcher.patch_existing_group(other, edit) == "applied"
    await groups.register_group(_GROUP)
    assert (await store.get("connector:workspace")).policy.groups == {"other": Exposure(mode="code_mode")}


async def test_exposure_only_patch_emits_one_event_and_repeated_mode_is_a_noop(
    database: Database, group: GroupInstance,
) -> None:
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog(("workspace",), ()), notifier,
    )
    for revision in (0, 1):
        patch = ConnectorPermissionPatch((), (), (GroupExposureUpdate("workspace", revision, "deferred"),))
        assert await patcher.patch_existing_group(group, patch) == "applied"

    state = await ExposureStore(database, ExposureDefaults()).get("connector:workspace")
    assert state.revision == 1
    assert state.policy.groups[group.group_id].mode == "deferred"
    events = await DatabaseEventStream(database).list_after(0, 100)
    assert [entry.event.event_type for entry in events] == ["mcp.provider_exposure.changed"]
    assert notifier.notifications == 1


async def test_patch_does_not_notify_when_commit_fails(
    database: Database, group: GroupInstance, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_session = database.session

    @asynccontextmanager
    async def fail_before_commit(
        *, mode: TransactionMode
    ) -> AsyncIterator[DatabaseSession]:
        async with original_session(mode=mode) as session:
            yield session
            if mode == TransactionMode.SERIALIZED_WRITE:
                raise PersistenceOperationError("commit failed")

    store = await create_group_permission_store(database)
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog((_TOOL.connector_id,), (_TOOL,)), notifier,
    )
    monkeypatch.setattr(database, "session", fail_before_commit)

    assert (
        await patcher.patch_existing_group(
            group, ConnectorPermissionPatch(
                _GRANT.connectors, _GRANT.capabilities, (GroupExposureUpdate("workspace", 0, "code_mode"),),
            ),
        )
        == ConnectorPermissionPatchFailure.STORAGE_UNAVAILABLE
    )
    assert await ExposureStore(database, ExposureDefaults()).get("connector:workspace") == ExposureState.direct()

    assert await store.list_group_permissions(group.group_id) == GroupPermissionSet(
        group.group_id, (), ()
    )
    assert await DatabaseEventStream(database).list_after(0, 100) == []
    assert notifier.notifications == 0


@pytest.mark.parametrize("revoke", (False, True), ids=("grant", "revoke"))
async def test_patch_propagates_unexpected_event_error_and_rolls_back(
    database: Database, group: GroupInstance, monkeypatch: pytest.MonkeyPatch, revoke: bool,
) -> None:
    store = await create_group_permission_store(database)
    notifier = _Notifier()
    patcher = create_existing_group_permission_patcher(
        database, _Catalog((_TOOL.connector_id,), (_TOOL,)), notifier,
    )
    if revoke:
        await patch_group_permissions(database, group, _GRANT)
    patch = _REVOKE if revoke else _GRANT
    previous = await store.list_group_permissions(group.group_id)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)
    reject_database_event_appends(database, monkeypatch)

    with pytest.raises(RuntimeError, match="event append failed"):
        await patcher.patch_existing_group(group, patch)

    assert await store.list_group_permissions(group.group_id) == previous
    assert await events.list_after(0, 100) == before
    assert notifier.notifications == 0
