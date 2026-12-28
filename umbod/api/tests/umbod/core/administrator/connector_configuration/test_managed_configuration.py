from collections.abc import AsyncIterator
from typing import Never
from uuid import UUID

import pytest
import pytest_asyncio
from pydantic import ValidationError

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.sdk_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.activation import create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal, ConfigurationRejected
from umbod.core.administrator.connector_configuration.capabilities import CapabilityManagement
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.managed import ManagedConfiguration, ManagedConfigurationState
from umbod.core.administrator.connector_configuration.models import ManagedDesiredState
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict, DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions import NoopPermissionChangeNotifier
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults


_TOOL = {"capability_kind": "tool", "capability_key": "disabled"}
_ENABLE = {**_TOOL, "operation": "set_capability_activation", "activation_status": "enabled"}
_ASK = {**_TOOL, "operation": "set_capability_invocation_policy", "mode": "ask", "expected_revision": 0}
_OVERRIDE = {"operation": "set_capability_description", "description": "Review", "expected_revision": 0}
_RESTORE = {"operation": "use_system_capability_description", "expected_revision": 1}
_EXPOSE = {
    "operation": "set_tool_exposure", "expected_revision": 0,
    "policy": {"mode": "direct", "groups": {"team": {"mode": "deferred"}}},
}
_GRANT = {**_TOOL, "status": "enabled"}
_GROUP = {
    "operation": "update_group_permissions", "group_id": "team",
    "instance_id": "a" * 32, "capabilities": [_GRANT],
}


@pytest.mark.parametrize("operations,reason", [
    pytest.param([_OVERRIDE, _ENABLE, _ENABLE], "repeat an SDK configuration target", id="activation"),
    pytest.param([_OVERRIDE, _ASK, _ASK], "repeat an SDK configuration target", id="policy"),
    pytest.param([_ASK, _OVERRIDE, _RESTORE], "repeat an SDK configuration target", id="description"),
    pytest.param([_ASK, _EXPOSE, _EXPOSE], "repeat an SDK configuration target", id="exposure"),
    pytest.param([_ASK, _GROUP, {**_GROUP, "capabilities": [{**_GRANT, "status": "disabled"}]}],
                 "repeat an SDK configuration target", id="group"),
    pytest.param([_ASK, {**_GROUP, "capabilities": [_GRANT, {**_GRANT, "status": "disabled"}]}],
                 "repeat a capability within a group", id="group-capability"),
])
def test_sdk_batch_rejects_repeated_targets(operations: list[dict[str, object]], reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        ManagedDesiredState.model_validate({"operations": operations})


@pytest.mark.parametrize("change,field,error", [
    pytest.param({"capabilities": [{**_GRANT, "capability_key": "*"}]}, "capability_key", "string_pattern_mismatch", id="wildcard"),
    pytest.param({"capabilities": []}, "capabilities", "too_short", id="empty-grants"),
    pytest.param({"connector_status": "disabled"}, "connector_status", "extra_forbidden", id="connector-grant"),
])
def test_sdk_group_patch_requires_exact_capability_grants(change: dict[str, object], field: str, error: str) -> None:
    with pytest.raises(ValidationError) as failure:
        ManagedDesiredState.model_validate({"operations": [_ASK, _ENABLE, {**_GROUP, **change}]})

    assert (field, error) in {(issue["loc"][-1], issue["type"]) for issue in failure.value.errors()}


def _unexpected_downstream() -> Never:
    raise AssertionError("Unexpected downstream catalog lookup")


@pytest_asyncio.fixture
async def sdk_configuration() -> AsyncIterator[tuple[ManagedConfiguration, UUID]]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        scenario = RevisionApplyScenario(database, RevisionTestRuntime())
        receipt, _, _ = await prepare_apply_scenario(scenario)
        await register_group_instance(database, "team")
        await register_group_instance(database, "writers")

        async def administration() -> ManagedSdkAdministration:
            return await create_managed_sdk_administration(database, scenario.runtime, scenario.http, supported_deployment=True)

        catalog = CapabilityCatalog(
            downstream=_unexpected_downstream, sdk=SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(database)),
            sdk_description=DatabaseManagedCapabilityDescriptionReader(database).read,
            activations=await create_capability_activation_store(database), policies=DatabaseConnectorInvocationPolicyStore(database),
        )
        descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        defaults = ExposureDefaults()
        management = CapabilityManagement(
            catalog, descriptions, CapabilityMutation(database, descriptions, defaults),
            await create_connector_publishing_store(database), administration, ExposureStore(database, defaults),
        )
        yield ManagedConfiguration(
            database, management, await create_group_permission_store(database), NoopPermissionChangeNotifier(),
            AdministratorAccess("admins"), lambda: AdministratorPrincipal(memberships=("admins",)),
        ), receipt.connector_id
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", ["policy", "description", "exposure"])
async def test_stale_sdk_edit_preserves_all_controls_and_events(
    sdk_configuration: tuple[ManagedConfiguration, UUID], stale: str,
) -> None:
    service, identifier = sdk_configuration
    initial = ManagedDesiredState.model_validate({"operations": [_ENABLE, _ASK, _OVERRIDE, _EXPOSE]})
    current = await service.update(identifier, initial)
    assert isinstance(current, ManagedConfigurationState)
    events = DatabaseEventStream(service.database)
    before = await events.list_after(0, 100)
    reverse = ManagedDesiredState.model_validate({"operations": [
        {**_ENABLE, "activation_status": "disabled"},
        {**_ASK, "mode": "direct", "expected_revision": 0 if stale == "policy" else 1},
        {**_RESTORE, "expected_revision": 0 if stale == "description" else 1},
        {**_EXPOSE, "policy": {"mode": "direct"}, "expected_revision": 0 if stale == "exposure" else 1},
    ]})

    result = await service.update(identifier, reverse)

    if stale == "policy":
        assert isinstance(result, ConnectorInvocationPolicyRevisionConflict)
    else:
        assert isinstance(result, ConfigurationRejected)
        assert result.error.code == ("tool_exposure_revision_conflict" if stale == "exposure" else "revision_conflict")
    assert await service.read(identifier) == current
    assert await events.list_after(0, 100) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("operations,code", [
    pytest.param([_ASK, _ENABLE, {**_GROUP, "group_id": "missing"}], "group_instance_changed", id="missing-group"),
    pytest.param([_ASK, _ENABLE, _GROUP], "group_instance_changed", id="wrong-instance"),
    pytest.param([_ENABLE, {**_ENABLE, "capability_key": "unknown"}], "capability_not_found", id="unknown-activation"),
    pytest.param([_OVERRIDE, {**_ASK, "capability_key": "unknown"}], "capability_not_found", id="unknown-policy"),
])
async def test_invalid_sdk_target_preserves_groups_controls_and_events(
    sdk_configuration: tuple[ManagedConfiguration, UUID], operations: list[dict[str, object]], code: str,
) -> None:
    service, identifier = sdk_configuration
    current = await service.read(identifier)
    groups = {group.group_id: group.instance_id for group in current.group_permissions}
    assert groups["team"] != _GROUP["instance_id"]
    grant = {**_GROUP, "group_id": "writers", "instance_id": groups["writers"]}
    desired = ManagedDesiredState.model_validate({"operations": [grant, *operations]})
    events = DatabaseEventStream(service.database)
    before = await events.list_after(0, 100)

    result = await service.update(identifier, desired)

    assert isinstance(result, ConfigurationRejected)
    assert result.error.code == code
    assert await service.read(identifier) == current
    assert await events.list_after(0, 100) == before
