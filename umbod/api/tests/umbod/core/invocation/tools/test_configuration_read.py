import pytest

from umbod.core.activation import ActivationStatus
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyUpdate,
    InMemoryConnectorInvocationPolicyStore,
)
from umbod.core.invocation.tools.configuration_mutation import ConnectorToolConfigurationSnapshot
from umbod.core.invocation.tools.configuration_read import read_tool_configuration_snapshots


@pytest.mark.asyncio
async def test_configuration_read_joins_only_selected_tools_in_order() -> None:
    store = InMemoryConnectorInvocationPolicyStore()
    await store.compare_and_set_batch((
        ConnectorInvocationPolicyUpdate(ConnectorInvocationPolicyKey("portable", "connector", "exact-Key"), "ask", 0),
        ConnectorInvocationPolicyUpdate(ConnectorInvocationPolicyKey("portable", "connector", "unlisted"), "ask", 0),
        ConnectorInvocationPolicyUpdate(ConnectorInvocationPolicyKey("portable", "other-connector", "exact-key"), "ask", 0),
        ConnectorInvocationPolicyUpdate(ConnectorInvocationPolicyKey("openapi", "connector", "exact-key"), "ask", 0),
    ))

    snapshots = await read_tool_configuration_snapshots(
        "portable",
        "connector",
        (("exact-key", ActivationStatus.ENABLED), ("exact-Key", ActivationStatus.DISABLED)),
        store,
    )

    assert snapshots == (
        ConnectorToolConfigurationSnapshot(operation_name="exact-key", activation_status=ActivationStatus.ENABLED, invocation_mode="direct", policy_revision=0),
        ConnectorToolConfigurationSnapshot(operation_name="exact-Key", activation_status=ActivationStatus.DISABLED, invocation_mode="ask", policy_revision=1),
    )
