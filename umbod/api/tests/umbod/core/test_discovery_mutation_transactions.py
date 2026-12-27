from collections.abc import AsyncIterator, Awaitable

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.messaging import reject_database_event_appends
from umbod.core.persistence import Database
from umbod.core.activation import ActivationStatus, ActivationStore, CapabilityActivationState, CapabilityRef, create_capability_activation_store
from umbod.core.capabilities.descriptions import ClearCapabilityDescriptionOverride, ConnectorCapabilityDescriptionKey, ConnectorCapabilityDescriptionOverrideStore, SetCapabilityDescriptionOverride
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from tests.support.administrator_configuration import policy_revisions
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.tool_exposure import ExposureDefaults
from umbod.core.administrator.connector_configuration.models import SetCapabilityActivation, SetCapabilityInvocationPolicy
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging.stores.event_stream import DatabaseEventStream


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", (
    "single_activation", "batch_activation", "tool_configuration", "activation_reconcile",
    "description_set", "description_clear", "description_delete",
))
async def test_discovery_event_append_failure_rolls_back_mutation(database: Database, monkeypatch: pytest.MonkeyPatch, mutation: str) -> None:
    activations: ActivationStore = await create_capability_activation_store(database)
    descriptions: ConnectorCapabilityDescriptionOverrideStore = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    ref = CapabilityRef(connector_kind="downstream_mcp", connector_id="test", capability_kind="tool", capability_key="echo")
    key = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="test")
    if mutation in ("description_clear", "description_delete"):
        await descriptions.set(SetCapabilityDescriptionOverride(key=key, description="Original", expected_revision=0))
    if mutation == "activation_reconcile":
        await activations.set_status(ref, ActivationStatus.ENABLED)
    original_description = await descriptions.get(key)
    original_activation = await activations.get_status(ref)
    events = DatabaseEventStream(database)
    original_events = await events.list_after(0, 100)
    reject_database_event_appends(
        database, monkeypatch,
        event_types=("connector.capability_activation.changed",) if mutation == "tool_configuration" else (),
    )
    attempt: Awaitable[object]
    if mutation == "single_activation":
        attempt = activations.set_status(ref, ActivationStatus.ENABLED)
    elif mutation == "batch_activation":
        attempt = activations.set_statuses((CapabilityActivationState(ref=ref, activation_status=ActivationStatus.ENABLED),))
    elif mutation == "tool_configuration":
        attempt = CapabilityMutation(database, descriptions, ExposureDefaults()).apply_and_read(
            key,
            (
                SetCapabilityActivation(
                    operation="set_capability_activation", capability_kind="tool",
                    capability_key="echo", activation_status="enabled",
                ),
                SetCapabilityInvocationPolicy(
                    operation="set_capability_invocation_policy", capability_kind="tool",
                    capability_key="echo", mode="ask", expected_revision=0,
                ),
            ),
            policy_revisions(key.kind, key.connector_id), "not_required", publish_tool_events=True,
        )
    elif mutation == "activation_reconcile":
        attempt = activations.reconcile("downstream_mcp", "test", "tool", ())
    elif mutation == "description_set":
        attempt = descriptions.set(SetCapabilityDescriptionOverride(key=key, description="Changed", expected_revision=0))
    elif mutation == "description_clear":
        attempt = descriptions.clear(ClearCapabilityDescriptionOverride(key=key, expected_revision=1))
    else:
        attempt = descriptions.delete(key)
    with pytest.raises(RuntimeError, match="event append failed"):
        await attempt
    assert await descriptions.get(key) == original_description
    assert await activations.get_status(ref) == original_activation
    assert await events.list_after(0, 100) == original_events
    policy = await DatabaseConnectorInvocationPolicyStore(database).get(ConnectorInvocationPolicyKey("downstream_mcp", "test", "echo"))
    assert policy is None
