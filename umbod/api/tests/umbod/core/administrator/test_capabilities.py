from typing import Never
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.support.portable_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.activation import create_capability_activation_store
from umbod.core.administrator.connector_configuration.capabilities import (
    CapabilityManagement, CapabilitySelection, PortableConfigurationCapabilities, PortableConfigurationSelection,
)
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.administrator.connector_configuration.models import (
    CapabilityPatch, SetCapabilityDescription, SetToolExposure, SystemDescriptionState, UseSystemCapabilityDescription,
)
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.portable.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.schema import CAPABILITY_DESCRIPTION_CONNECTOR_ID, MANAGED_CAPABILITY_DESCRIPTION_TABLE
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.persistence import Database, DeleteQuery, Equals, TransactionMode
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import Exposure, ExposureDefaults, ProviderExposure


def _unused() -> Never:
    raise AssertionError("Unexpected catalog or tool administration access")


async def _management(database: Database) -> CapabilityManagement:
    catalog = CapabilityCatalog(
        native=_unused, downstream=_unused, portable=PortableConnectorCatalog(DatabaseManagedConnectorCatalogStore(database)),
        portable_description=DatabaseManagedCapabilityDescriptionReader(database).read,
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
        receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(database, RevisionTestRuntime()))
        selection = PortableConfigurationSelection(receipt.connector_id)
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(
                MANAGED_CAPABILITY_DESCRIPTION_TABLE,
                DeleteQuery(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, selection.connector_id)),
            )
        management = await _management(database)
        current = await management.read(selection)
        assert isinstance(current, PortableConfigurationCapabilities)
        assert current.override == SystemDescriptionState(state="system", revision=0)
        assert current.description is None
        await register_group_instance(database, "team")
        exposure = SetToolExposure(
            operation="set_tool_exposure", expected_revision=0,
            policy=ProviderExposure(groups={"team": Exposure(mode="deferred")}),
        )
        result = await management.patch(selection, CapabilityPatch(operations=(exposure,)))
        assert isinstance(result, PortableConfigurationCapabilities)
        assert result.override == current.override
        assert result.exposure is not None and result.exposure.revision == 1
        for change in (
            SetCapabilityDescription(operation="set_capability_description", expected_revision=0, description="New"),
            UseSystemCapabilityDescription(operation="use_system_capability_description", expected_revision=0),
        ):
            with pytest.raises(ManagedCatalogUnavailable):
                await management.patch(selection, CapabilityPatch(operations=(change,)))
        assert await management.read(selection) == result
        with pytest.raises(ManagedCatalogUnavailable):
            await management.read(CapabilitySelection("portable", selection.connector_id, frozenset({"description"})))
        with pytest.raises(ManagedConnectorNotFound):
            await management.read(PortableConfigurationSelection(uuid4()))
    finally:
        await runtime.shutdown()
