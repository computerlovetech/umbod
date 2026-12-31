from dataclasses import replace
from typing import Never
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.sdk_revision_application import AUTHOR, BASELINE_SOURCE, RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.activation import create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration.managed import ManagedConfiguration, ManagedConfigurationState
from umbod.core.administrator.connector_configuration import AdministratorPrincipal, ConfigurationRejected, SetCapabilityActivation
from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.sdk.managed import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.administration import ManagedSdkAdministration
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging import DatabaseEventStream
from umbod.core.administrator.connector_configuration.capabilities import (
    CapabilityManagement, CapabilitySelection, SdkConfigurationCapabilities, SdkConfigurationSelection,
)
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import (
    CapabilityPatch, ConnectorDesiredState, SetCapabilityDescription, SystemDescriptionState, UseSystemCapabilityDescription,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.catalog import SdkConnectorCatalog
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.schema import CAPABILITY_DESCRIPTION_CONNECTOR_ID, MANAGED_CAPABILITY_DESCRIPTION_TABLE
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import Database, DeleteQuery, Equals, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.permissions import NoopPermissionChangeNotifier
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.tool_exposure import ExposureDefaults


def _unused() -> Never:
    raise AssertionError("Unexpected catalog or tool administration access")


async def _management(database: Database) -> CapabilityManagement:
    catalog = CapabilityCatalog(
        downstream=_unused, sdk=SdkConnectorCatalog(DatabaseManagedConnectorCatalogStore(database)),
        sdk_description=DatabaseManagedCapabilityDescriptionReader(database).read,
        activations=await create_capability_activation_store(database), policies=DatabaseConnectorInvocationPolicyStore(database),
    )
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    defaults = ExposureDefaults()
    return CapabilityManagement(
        catalog, descriptions, CapabilityMutation(database, descriptions, defaults),
        await create_connector_publishing_store(database), _unused, ExposureStore(database, defaults),
    )


@pytest.mark.asyncio
async def test_override_projection_skips_missing_authored_description_only_for_unrelated_operations() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        scenario = RevisionApplyScenario(database, RevisionTestRuntime())
        receipt, _, _ = await prepare_apply_scenario(scenario)
        selection = SdkConfigurationSelection(receipt.connector_id)
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(
                MANAGED_CAPABILITY_DESCRIPTION_TABLE,
                DeleteQuery(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, selection.connector_id)),
            )
        management = await _management(database)
        current = await management.read(selection)
        assert isinstance(current, SdkConfigurationCapabilities)
        assert current.override == SystemDescriptionState(state="system", revision=0)
        assert current.description is None
        group = await register_group_instance(database, "team")

        async def administration() -> ManagedSdkAdministration:
            return await create_managed_sdk_administration(database, scenario.runtime, scenario.http, supported_deployment=True)

        service = ManagedConfiguration(
            database, replace(management, sdk=administration), await create_group_permission_store(database),
            NoopPermissionChangeNotifier(), AdministratorAccess("admins"), lambda: AdministratorPrincipal(memberships=("admins",)),
        )
        desired = ConnectorDesiredState.model_validate({"operations": [{
            "operation": "patch_group_grant", **group.model_dump(),
            "patch": {"operation": "patch_connectors", "exposures": [{
                "connector_id": sdk_permission_id(receipt.connector_id), "mode": "deferred", "expected_revision": 0,
            }]},
        }]})
        updated = await service.update(receipt.connector_id, desired)
        assert isinstance(updated, ManagedConfigurationState)
        result = updated.capabilities
        assert isinstance(result, SdkConfigurationCapabilities)
        assert result.override == current.override
        assert result.exposure is not None and result.exposure.revision == 1
        store = ExposureStore(database, ExposureDefaults())
        assert await store.get(f"connector:{sdk_permission_id(receipt.connector_id)}") == result.exposure
        for change in (
            SetCapabilityDescription(operation="set_capability_description", expected_revision=0, description="New"),
            UseSystemCapabilityDescription(operation="use_system_capability_description", expected_revision=0),
        ):
            with pytest.raises(ManagedCatalogUnavailable):
                await management.patch(selection, CapabilityPatch(operations=(change,)))
        assert await management.read(selection) == result
        with pytest.raises(ManagedCatalogUnavailable):
            await management.read(CapabilitySelection("sdk", selection.connector_id, frozenset({"description"})))
        with pytest.raises(ManagedConnectorNotFound):
            await management.read(SdkConfigurationSelection(uuid4()))
    finally:
        await runtime.shutdown()


async def _inactive_connector(scenario: RevisionApplyScenario) -> ManagedConnectorReceipt:
    draft = await scenario.drafts.create(AUTHOR, BASELINE_SOURCE)
    receipt = await scenario.submission.submit(AUTHOR, draft.draft_id, draft.revision_id)
    assert isinstance(receipt, ManagedConnectorReceipt)
    return receipt


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["prompt", "resource", "resource_template"])
async def test_unknown_sdk_identity_rejects_mixed_patch_atomically(kind: CapabilityKind) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        scenario = RevisionApplyScenario(database, RevisionTestRuntime())
        receipt = await _inactive_connector(scenario)

        async def administration() -> ManagedSdkAdministration:
            return await create_managed_sdk_administration(database, scenario.runtime, scenario.http, supported_deployment=True)

        management = replace(await _management(database), sdk=administration)
        selection = CapabilitySelection("sdk", str(receipt.connector_id), frozenset({"tools", "description"}))
        before = await management.read(selection)
        patch = CapabilityPatch(operations=(
            SetCapabilityActivation(
                operation="set_capability_activation", capability_kind="tool", capability_key="disabled", activation_status="enabled",
            ),
            SetCapabilityDescription(operation="set_capability_description", expected_revision=0, description="Uncommitted"),
            SetCapabilityActivation(
                operation="set_capability_activation", capability_kind=kind, capability_key="disabled", activation_status="enabled",
            ),
        ))

        result = await management.patch(selection, patch)

        assert isinstance(result, ConfigurationRejected)
        assert result.error.code == "capability_not_found"
        assert await management.read(selection) == before
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sdk_description_emits_only_committed_set_and_clear_with_permission_identity() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        receipt = await _inactive_connector(RevisionApplyScenario(database, RevisionTestRuntime()))
        management = await _management(database)
        selection = CapabilitySelection("sdk", str(receipt.connector_id), frozenset({"description"}))
        change = SetCapabilityDescription(operation="set_capability_description", expected_revision=0, description="Curated")
        reset = UseSystemCapabilityDescription(operation="use_system_capability_description", expected_revision=1)

        await management.patch(selection, CapabilityPatch(operations=(change,)))
        for stale in (change, reset.model_copy(update={"expected_revision": 0})):
            assert isinstance(await management.patch(selection, CapabilityPatch(operations=(stale,))), ConfigurationRejected)
        await management.patch(selection, CapabilityPatch(operations=(reset,)))

        events = await DatabaseEventStream(database).list_after_types(0, 20, ("connector.capability_description_override.changed",))
        assert [event.event.metadata for event in events] == [
            {"connector_kind": "sdk", "connector_id": sdk_permission_id(receipt.connector_id),
             "action": action, "revision": str(revision)}
            for action, revision in (("set", 1), ("clear", 2))
        ]
    finally:
        await runtime.shutdown()
