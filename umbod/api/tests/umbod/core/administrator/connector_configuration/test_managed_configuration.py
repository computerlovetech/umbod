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
from umbod.core.administrator.connector_configuration.models import ConnectorDesiredState
from umbod.core.identity.sdk import sdk_permission_id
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
_ID = sdk_permission_id(UUID(int=1))
_GRANT = {**_TOOL, "connector_id": _ID, "permission_status": "enabled"}
_EXPOSURE = {"connector_id": _ID, "expected_revision": 0, "mode": "deferred"}


def _group(name: str, instance: str, **changes: object) -> dict[str, object]:
    return {
        "operation": "patch_group_grant", "group_id": name, "instance_id": instance,
        "patch": {"operation": "patch_connectors", **changes},
    }


_GROUP = _group("team", "a" * 32, capabilities=[_GRANT])


@pytest.mark.parametrize("operations,reason", [
    pytest.param([_OVERRIDE, _ENABLE, _ENABLE], "repeat a configuration target", id="activation"),
    pytest.param([_OVERRIDE, _ASK, _ASK], "repeat a configuration target", id="policy"),
    pytest.param([_ASK, _OVERRIDE, _RESTORE], "repeat a configuration target", id="description"),
    pytest.param([_ASK, _group("team", "a" * 32, exposures=[_EXPOSURE, _EXPOSURE])],
                 "Duplicate permission or exposure target", id="exposure"),
    pytest.param([_ASK, _GROUP, _group("team", "b" * 32, exposures=[_EXPOSURE])],
                 "repeat a configuration target", id="group"),
    pytest.param([_ASK, _group("team", "a" * 32, capabilities=[_GRANT, {**_GRANT, "permission_status": "disabled"}])],
                 "Duplicate permission or exposure target", id="group-capability"),
    pytest.param([_ASK, _group("team", "a" * 32, exposures=[_EXPOSURE]),
                  _group("writers", "b" * 32, exposures=[{**_EXPOSURE, "expected_revision": 1}])],
                 "same exposure revision", id="inconsistent-revisions"),
])
def test_configuration_rejects_repeated_targets_or_inconsistent_revisions(operations: list[dict[str, object]], reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        ConnectorDesiredState.model_validate({"operations": operations})


@pytest.mark.parametrize("change,reason", [
    pytest.param({"capabilities": [{**_GRANT, "capability_key": "*"}]}, "exact capability key", id="wildcard"),
    pytest.param({"capabilities": [{**_GRANT, "connector_id": "*"}]}, "exact connector ID", id="wildcard-connector"),
    pytest.param({"capabilities": []}, "At least one permission", id="empty-grants"),
    pytest.param({"connector_status": "disabled"}, "extra_forbidden", id="connector-grant"),
    pytest.param({"operation": "set_internal_exposure"}, "literal_error", id="non-connector-patch"),
])
def test_configuration_requires_exact_connector_patches(change: dict[str, object], reason: str) -> None:
    with pytest.raises(ValidationError, match=reason):
        ConnectorDesiredState.model_validate({"operations": [_ASK, _ENABLE, _group("team", "a" * 32, **change)]})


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
    groups = {item.group_id: item.instance_id for item in (await service.read(identifier)).group_permissions}

    def exposure(revision: int, mode: str) -> dict[str, object]:
        return _group("team", groups["team"], exposures=[{
            "connector_id": sdk_permission_id(identifier), "expected_revision": revision, "mode": mode,
        }])

    initial = ConnectorDesiredState.model_validate({"operations": [_ENABLE, _ASK, _OVERRIDE, exposure(0, "deferred")]})
    current = await service.update(identifier, initial)
    assert isinstance(current, ManagedConfigurationState)
    events = DatabaseEventStream(service.database)
    before = await events.list_after(0, 100)
    reverse = ConnectorDesiredState.model_validate({"operations": [
        {**_ENABLE, "activation_status": "disabled"},
        {**_ASK, "mode": "direct", "expected_revision": 0 if stale == "policy" else 1},
        {**_RESTORE, "expected_revision": 0 if stale == "description" else 1},
        exposure(0 if stale == "exposure" else 1, "inherit"),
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
@pytest.mark.parametrize("target,code", [
    ("missing-group", "group_instance_changed"),
    ("wrong-instance", "group_instance_changed"),
    ("unknown-activation", "capability_not_found"),
    ("unknown-policy", "capability_not_found"),
    ("whole-connector", "unsupported_resource_kind"),
    ("wrong-capability-connector", "unsupported_resource_kind"),
    ("wrong-exposure-connector", "unsupported_resource_kind"),
])
async def test_invalid_sdk_target_preserves_groups_controls_and_events(
    sdk_configuration: tuple[ManagedConfiguration, UUID], target: str, code: str,
) -> None:
    service, identifier = sdk_configuration
    current = await service.read(identifier)
    groups = {group.group_id: group.instance_id for group in current.group_permissions}
    connector_id = sdk_permission_id(identifier)
    capability = {**_GRANT, "connector_id": connector_id}
    grant = _group("writers", groups["writers"], capabilities=[capability])
    changes = {
        "missing-group": _group("missing", groups["team"], capabilities=[capability]),
        "wrong-instance": _group("team", groups["writers"], capabilities=[capability]),
        "unknown-activation": {**_ENABLE, "capability_key": "unknown"},
        "unknown-policy": {**_ASK, "capability_key": "unknown"},
        "whole-connector": _group("team", groups["team"], connectors=[{"connector_id": connector_id, "permission_status": "enabled"}]),
        "wrong-capability-connector": _group("team", groups["team"], capabilities=[{**capability, "connector_id": str(identifier)}]),
        "wrong-exposure-connector": _group("team", groups["team"], exposures=[{**_EXPOSURE, "connector_id": str(identifier)}]),
    }
    desired = ConnectorDesiredState.model_validate({"operations": [_ENABLE, _ASK, _OVERRIDE, grant, changes[target]]})
    events = DatabaseEventStream(service.database)
    before = await events.list_after(0, 100)

    result = await service.update(identifier, desired)

    assert isinstance(result, ConfigurationRejected)
    assert result.error.code == code
    assert await service.read(identifier) == current
    assert await events.list_after(0, 100) == before
