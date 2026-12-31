import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.support.explicit_group_grants import register_group_instance
from tests.support.groups import delete_group
from umbod.core.administrator.access import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration.models import AdministratorPrincipal
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetNotFound
from umbod.core.groups.models import GroupDeleted, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.group_exposure import (
    GroupConnectorOverride, GroupExposureService, GroupProviderChange,
)
from umbod.core.system_settings.provider_exposure import (
    ExposureRejection, InternalExposureSettings, save_exposure_state,
)
from umbod.core.tool_exposure import Exposure, ExposureState, ProviderExposure

pytestmark = pytest.mark.asyncio

_ADMIN = AdministratorPrincipal(memberships=("admin",))
_GROUP = "A / B+C"
_KEY = "internal:filesystem"
_CHANGE = GroupProviderChange(provider_key=_KEY, expected_revision=0, mode="direct")


@pytest.fixture
def service(database: Database) -> GroupExposureService:
    return GroupExposureService(database, AdministratorAccess("admin"), "deferred", registry=DEFAULT_TARGET_REGISTRY)


@pytest_asyncio.fixture
async def target(database: Database) -> GrantTarget:
    await create_group_management(database).register_group(RegisterGroup(group_id=_GROUP))
    instance = await DatabaseGroupInstanceLookup(database).find_group_instance(_GROUP)
    assert instance is not None
    return GrantTarget(kind="group", target_id=instance.instance_id)


async def test_set_and_inherit_preserve_other_groups_and_deployed_default(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    other_group = await register_group_instance(database, "other")
    settings = InternalExposureSettings(database, "deferred")
    other = Exposure(mode="code_mode")
    original = ProviderExposure(mode="deferred", groups={"other": other})
    change = GroupProviderChange(provider_key=_KEY, mode=other.mode, expected_revision=0)
    assert await service.patch(_ADMIN, other_group, change) == "applied"
    initial = await service.read(_ADMIN, target, include_providers=True)
    filesystem = next(item for item in initial.providers if item.key == _KEY)
    assert (filesystem.default_mode, filesystem.mode, filesystem.revision) == ("deferred", "inherit", 1)
    change = GroupProviderChange(provider_key=_KEY, mode="direct", expected_revision=filesystem.revision)
    assert await service.patch(_ADMIN, target, change) == "applied"
    assert await settings.read("filesystem") == ExposureState(
        revision=2, policy=ProviderExposure(mode="deferred", groups={"other": other, _GROUP: Exposure(mode="direct")}),
    )
    refreshed = await service.read(_ADMIN, target, include_providers=True)
    edited = next(item for item in refreshed.providers if item.key == _KEY)
    assert edited.mode == "direct"
    reset = GroupProviderChange(provider_key=_KEY, mode="inherit", expected_revision=edited.revision)
    assert await service.patch(_ADMIN, target, reset) == "applied"
    assert await settings.read("filesystem") == ExposureState(revision=3, policy=original)


async def test_stale_and_unchanged_patches_neither_advance_revision_nor_notify(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    assert await service.patch(_ADMIN, target, _CHANGE) == "applied"
    stale = await service.patch(_ADMIN, target, _CHANGE)
    assert isinstance(stale, ExposureRejection)
    assert stale.code == "tool_exposure_revision_conflict"
    unchanged = GroupProviderChange(provider_key=_KEY, expected_revision=1, mode="direct")
    assert await service.patch(_ADMIN, target, unchanged) == "applied"
    assert (await InternalExposureSettings(database, "deferred").read("filesystem")).revision == 1
    events = await DatabaseEventStream(database).list_after(0, 10)
    assert [item.event.event_type for item in events] == ["mcp.provider_exposure.changed"]


async def test_hidden_builtins_leave_only_selected_groups_connector_overrides(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    assert await service.patch(_ADMIN, target, _CHANGE) == "applied"
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for name, group in (("own", _GROUP), ("other", "other")):
            policy = ProviderExposure(groups={group: Exposure(mode="code_mode")})
            await save_exposure_state(session, f"connector:{name}", ExposureState(revision=1, policy=policy))
    selected = await service.read(_ADMIN, target, include_providers=False)
    assert selected.providers == ()
    assert selected.overrides == (GroupConnectorOverride(provider_key="connector:own", mode="code_mode"),)


async def test_recreated_group_invalidates_previously_read_instance(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    current = await service.read(_ADMIN, target, include_providers=True)
    assert await delete_group(database, current.group.group_id) == GroupDeleted()
    await create_group_management(database).register_group(RegisterGroup(group_id=_GROUP))
    with pytest.raises(GrantTargetNotFound):
        await service.read(_ADMIN, target, include_providers=True)
    result = await service.patch(_ADMIN, current.group, _CHANGE)
    assert result == await service.patch(_ADMIN, target, _CHANGE)
    assert isinstance(result, ExposureRejection)
    assert result.code == "group_instance_changed"
    assert await InternalExposureSettings(database, "direct").read("filesystem") == ExposureState.direct()


async def test_valid_instance_with_another_group_id_cannot_change_exposure(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    other = await register_group_instance(database, "other")
    mismatch = other.model_copy(update={"instance_id": target.target_id})
    result = await service.patch(_ADMIN, mismatch, _CHANGE)
    assert isinstance(result, ExposureRejection)
    assert result.code == "group_instance_changed"
    assert await DatabaseEventStream(database).list_after(0, 1) == []
    assert await service.patch(_ADMIN, other, _CHANGE) == "applied"


async def test_connector_key_rejected_without_writing_settings(
    database: Database, service: GroupExposureService, target: GrantTarget,
) -> None:
    change = GroupProviderChange(provider_key="connector:calendar", expected_revision=0, mode="direct")
    result = await service.patch(_ADMIN, target, change)
    assert isinstance(result, ExposureRejection)
    assert result.code == "invalid_provider_key"
    assert not (await service.read(_ADMIN, target, include_providers=True)).overrides
    assert await DatabaseEventStream(database).list_after(0, 1) == []


async def test_administrator_required_for_both_exposure_operations(
    service: GroupExposureService, target: GrantTarget,
) -> None:
    unauthorized = AdministratorPrincipal(memberships=())
    with pytest.raises(AdministratorAccessDenied):
        await service.read(unauthorized, target, include_providers=False)
    with pytest.raises(AdministratorAccessDenied):
        await service.patch(unauthorized, target, _CHANGE)


@pytest.mark.parametrize(("field", "value", "error"), [
    ("expected_revision", True, "int_type"),
    ("expected_revision", -1, "greater_than_equal"),
    ("mode", "unknown", "literal_error"),
    ("policy", {"groups": {}}, "extra_forbidden"),
])
async def test_group_change_rejects_invalid_input(field: str, value: object, error: str) -> None:
    with pytest.raises(ValidationError) as caught:
        GroupProviderChange.model_validate({**_CHANGE.model_dump(), field: value})
    assert {(item["loc"][0], item["type"]) for item in caught.value.errors()} == {(field, error)}
