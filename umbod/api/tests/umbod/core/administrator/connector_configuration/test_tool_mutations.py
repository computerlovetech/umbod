from collections.abc import AsyncIterator
from typing import Literal

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from tests.support.administrator_configuration import policy_revisions
from umbod.core.administrator.connector_configuration.capability_mutation import CapabilityMutation
from umbod.core.tool_exposure import ExposureDefaults
from umbod.core.administrator.connector_configuration.models import SetCapabilityActivation, SetCapabilityInvocationPolicy
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRevisionConflict
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.persistence import Database

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest_asyncio.fixture
async def mutation(database: Database) -> CapabilityMutation:
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    return CapabilityMutation(database, descriptions, ExposureDefaults())


def _enable(name: str) -> SetCapabilityActivation:
    return SetCapabilityActivation(
        operation="set_capability_activation", capability_kind="tool",
        capability_key=name, activation_status="enabled",
    )


def _policy(name: str, mode: Literal["ask", "direct"], revision: int) -> SetCapabilityInvocationPolicy:
    return SetCapabilityInvocationPolicy(
        operation="set_capability_invocation_policy", capability_kind="tool",
        capability_key=name, mode=mode, expected_revision=revision,
    )


@pytest.mark.parametrize("publish", [True, False])
async def test_combined_update_emits_only_changed_published_activations_and_all_policy_changes(
    database: Database, mutation: CapabilityMutation, publish: bool,
) -> None:
    key = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="connector")
    events = DatabaseEventStream(database)
    for revision in (0, 1):
        result = await mutation.apply_and_read(
            key, (_enable("tool"), _policy("tool", "ask", revision)),
            policy_revisions(key.kind, key.connector_id), "not_required", publish_tool_events=publish,
        )
        assert result == (("tool", 1),)

    activations = await create_capability_activation_store(database)
    assert await activations.get_status(CapabilityRef(key.kind, "connector", "tool", "tool")) == ActivationStatus.ENABLED
    policy = await DatabaseConnectorInvocationPolicyStore(database).get(ConnectorInvocationPolicyKey(key.kind, "connector", "tool"))
    assert policy is not None
    assert (policy.mode, policy.revision) == ("ask", 1)
    emitted = [entry.event for entry in await events.list_after(0, 10)]
    expected = ["connector.invocation_policy.changed"]
    if publish:
        expected.append("connector.capability_activation.changed")
    assert sorted(event.event_type for event in emitted) == sorted(expected)
    assert all(event.metadata["connector_kind"] == key.kind for event in emitted)


async def test_all_stale_policies_reported_without_persisting_other_changes_or_events(
    database: Database, mutation: CapabilityMutation,
) -> None:
    key = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="connector")
    initial = await mutation.apply_and_read(
        key, (_policy("first", "ask", 0), _policy("second", "ask", 0)),
        policy_revisions(key.kind, key.connector_id), "not_required", publish_tool_events=True,
    )
    assert initial == (("first", 1), ("second", 1))
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 10)

    conflict = await mutation.apply_and_read(
        key,
        (_enable("activation"), _policy("fresh", "ask", 0), _policy("first", "direct", 0), _policy("second", "direct", 0)),
        policy_revisions(key.kind, key.connector_id), "not_required", publish_tool_events=True,
    )

    assert isinstance(conflict, ConnectorInvocationPolicyRevisionConflict)
    assert [(item.key.operation_name, item.current_revision) for item in conflict.conflicts] == [("first", 1), ("second", 1)]
    assert await events.list_after(0, 10) == before
    activations = await create_capability_activation_store(database)
    assert await activations.get_status(CapabilityRef(key.kind, key.connector_id, "tool", "activation")) == ActivationStatus.DISABLED
    policies = await DatabaseConnectorInvocationPolicyStore(database).list(tuple(
        ConnectorInvocationPolicyKey(key.kind, key.connector_id, name) for name in ("activation", "fresh", "first", "second")
    ))
    assert [item.revision if item else 0 for item in policies] == [0, 0, 1, 1]


async def test_enabling_another_tool_preserves_omitted_activations(
    database: Database, mutation: CapabilityMutation,
) -> None:
    key = ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="connector")
    activations = await create_capability_activation_store(database)
    for name in ("lookup", "echo"):
        await mutation.apply_and_read(
            key, (_enable(name),), policy_revisions(key.kind, key.connector_id),
            "not_required", publish_tool_events=True,
        )
        assert await activations.get_status(CapabilityRef(key.kind, key.connector_id, "tool", name)) == ActivationStatus.ENABLED
    assert await activations.get_status(CapabilityRef(key.kind, key.connector_id, "tool", "lookup")) == ActivationStatus.ENABLED
