import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.administrator_configuration import policy_revisions
from tests.support.sdk_revision_application import RevisionApplyScenario, RevisionTestRuntime, prepare_apply_scenario
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.administrator.connector_configuration import (
    ConfigurationRejected, SetCapabilityActivation, SetCapabilityInvocationPolicy,
)
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.managed.administration import ManagedCapabilityChange
from umbod.core.connectors.sdk.managed.factory import create_managed_sdk_administration
from umbod.core.connectors.sdk.managed.schema import MANAGED_INVENTORY_CONNECTOR_ID, MANAGED_INVENTORY_TABLE
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.invocation import ConnectorInvocationPolicyKey, DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import DeleteQuery, Equals, TransactionMode
from umbod.core.tool_exposure import ExposureDefaults


@pytest.mark.asyncio
async def test_withdrawn_sdk_inventory_prevents_activation_policy_and_events() -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        scenario = RevisionApplyScenario(database, RevisionTestRuntime())
        receipt, _, _ = await prepare_apply_scenario(scenario)
        key = ConnectorCapabilityDescriptionKey(kind="sdk", connector_id=sdk_permission_id(receipt.connector_id))
        administration = await create_managed_sdk_administration(database, scenario.runtime, scenario.http, supported_deployment=True)
        reviewed = await administration.validate_capability_changes(
            receipt.connector_id, frozenset({("tool", "disabled")}), enables_capabilities=True, changes_policy=True,
        )
        assert isinstance(reviewed, ManagedCapabilityChange)
        descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
        mutation = CapabilityMutation(database, descriptions, ExposureDefaults())
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.delete(
                MANAGED_INVENTORY_TABLE, DeleteQuery(Equals(MANAGED_INVENTORY_CONNECTOR_ID, str(receipt.connector_id))),
            )
        events = DatabaseEventStream(database)
        before = await events.list_after(0, 100)
        operations = (
            SetCapabilityActivation(
                operation="set_capability_activation", capability_kind="tool", capability_key="disabled", activation_status="enabled",
            ),
            SetCapabilityInvocationPolicy(
                operation="set_capability_invocation_policy", capability_kind="tool", capability_key="disabled",
                mode="ask", expected_revision=0,
            ),
        )

        result = await mutation.apply_and_read(
            key, operations, policy_revisions(key.kind, key.connector_id), reviewed, publish_tool_events=True,
        )

        assert isinstance(result, ConfigurationRejected)
        assert result.error.code == "capability_not_found"
        assert await events.list_after(0, 100) == before
        activation = await create_capability_activation_store(database)
        assert await activation.get_status(CapabilityRef("sdk", key.connector_id, "tool", "disabled")) == ActivationStatus.DISABLED
        policy = DatabaseConnectorInvocationPolicyStore(database)
        assert await policy.get(ConnectorInvocationPolicyKey("sdk", key.connector_id, "disabled")) is None
    finally:
        await runtime.shutdown()
