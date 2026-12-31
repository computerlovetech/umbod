from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.messaging import reject_database_event_appends
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.administrator.connector_configuration import (
    AdministratorPrincipal,
    ConfigurationRejected,
    ConfigurationResult,
    ConfigurationSucceeded,
    ConnectorConfigurationMutationWriter,
    ConnectorDesiredState,
    ConnectorReference,
    ReadConnectorConfiguration,
    SetCapabilityActivation,
    SetCapabilityDescription,
    SetCapabilityInvocationPolicy,
    PatchGroupGrant,
    UpsertConnectorConfiguration,
)
from umbod.core.capabilities.descriptions.overrides import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.capabilities.descriptions.stores.service import (
    ConnectorCapabilityDescriptionOverrideStoreService,
)
from umbod.core.administrator.connector_configuration.mutation import (
    CatalogAdministratorConfigurationMutation,
)
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.administrator.connector_configuration.reader import (
    CatalogAdministratorConnectorConfigurationReader,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.persistence import Database
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults, ExposureState


class CatalogStore:
    async def has_connector(self, connector: ConnectorReference) -> bool:
        return connector.connector_id == "inventory"

    async def list_capabilities(
        self, connector: ConnectorReference
    ) -> tuple[CapabilityIdentity, ...]:
        return (CapabilityIdentity(
            connector_kind=connector.connector_kind,
            connector_id=connector.connector_id,
            capability_kind="tool",
            capability_key="listItems",
        ),)


class UnusedResultReader:
    async def read(self, request: ReadConnectorConfiguration) -> ConfigurationResult:
        raise AssertionError("failed mutations must not read a success result")


@pytest.mark.asyncio
async def test_mutation_port_rolls_back_prior_writes_when_persistence_fails(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    activations = CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE)
    policies = DatabaseConnectorInvocationPolicyStore(database)
    descriptions = ConnectorCapabilityDescriptionOverrideStoreService(
        database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
    )
    permissions = GroupPermissionStoreService(database)
    mutation: ConnectorConfigurationMutationWriter = CatalogAdministratorConfigurationMutation(
        database,
        CatalogStore(),
        UnusedResultReader(),
        descriptions,
        permissions, ExposureDefaults(),
    )
    group = await register_group_instance(database, "engineering")
    await ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE).save(
        SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id="inventory", display_name="Inventory", endpoint_url="https://inventory.example.test/mcp",
        ))
    )
    before = await DatabaseEventStream(database).list_after(0, 100)
    connector = ConnectorReference(connector_kind="downstream_mcp", connector_id="inventory")
    request = UpsertConnectorConfiguration(
        principal=AdministratorPrincipal(memberships=("umbod-administrators",)),
        connector=connector,
        desired_state=ConnectorDesiredState(
            operations=(
                SetCapabilityActivation(
                    operation="set_capability_activation",
                    capability_kind="tool",
                    capability_key="listItems",
                    activation_status="enabled",
                ),
                SetCapabilityInvocationPolicy(
                    operation="set_capability_invocation_policy",
                    capability_kind="tool",
                    capability_key="listItems",
                    mode="ask",
                    expected_revision=0,
                ),
                SetCapabilityDescription(
                    operation="set_capability_description",
                    description="Must roll back",
                    expected_revision=0,
                ),
                PatchGroupGrant.model_validate({
                    "operation": "patch_group_grant", **group.model_dump(),
                    "patch": {
                        "operation": "patch_connectors",
                        "connectors": [{"connector_id": "inventory", "permission_status": "enabled"}],
                        "capabilities": [{
                            "connector_id": "inventory", "capability_kind": "tool", "capability_key": "listItems",
                            "permission_status": "enabled",
                        }],
                        "exposures": [{"connector_id": "inventory", "expected_revision": 0, "mode": "deferred"}],
                    },
                }),
            ),
        ),
    )

    reject_database_event_appends(database, monkeypatch, event_types=("mcp.provider_exposure.changed",))
    with pytest.raises(RuntimeError, match="event append failed"):
        await mutation.upsert(request)

    activation = await activations.get_status(
        CapabilityRef("downstream_mcp", "inventory", "tool", "listItems")
    )
    policy = await policies.get(
        ConnectorInvocationPolicyKey("downstream_mcp", "inventory", "listItems")
    )
    description = await descriptions.get(
        ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id="inventory")
    )
    group_permissions = await permissions.list_group_permissions("engineering")

    assert await ExposureStore(database, ExposureDefaults()).get("connector:inventory") == ExposureState.direct()
    assert activation == ActivationStatus.DISABLED
    assert policy is None
    assert description.revision == 0
    assert group_permissions.connector_ids == ()
    assert group_permissions.capabilities == ()
    assert await DatabaseEventStream(database).list_after(0, 100) == before


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


def _mutation(database: Database) -> CatalogAdministratorConfigurationMutation:
    catalog = CatalogStore()
    activations = CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE)
    policies = DatabaseConnectorInvocationPolicyStore(database)
    descriptions = ConnectorCapabilityDescriptionOverrideStoreService(
        database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
    )
    permissions = GroupPermissionStoreService(database)
    reader = CatalogAdministratorConnectorConfigurationReader(
        catalog, activations, policies, descriptions, permissions, ExposureStore(database, ExposureDefaults())
    )
    return CatalogAdministratorConfigurationMutation(
        database, catalog, reader, descriptions, permissions, ExposureDefaults()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["enabled", "disabled"])
async def test_unknown_group_rejects_grant_and_revocation_without_persisting_group_or_events(database: Database, status: str) -> None:
    mutation = _mutation(database)
    permissions = GroupPermissionStoreService(database)
    request = UpsertConnectorConfiguration(
        principal=AdministratorPrincipal(memberships=("umbod-administrators",)),
        connector=ConnectorReference(connector_kind="downstream_mcp", connector_id="inventory"),
        desired_state=ConnectorDesiredState.model_validate({"operations": [{
            "operation": "patch_group_grant", "group_id": "unknown", "instance_id": "a" * 32,
            "patch": {
                "operation": "patch_connectors",
                "connectors": [{"connector_id": "inventory", "permission_status": status}],
                "capabilities": [{
                    "connector_id": "inventory", "capability_kind": "tool", "capability_key": "listItems",
                    "permission_status": status,
                }],
            },
        }]}),
    )
    result = await mutation.upsert(request)
    assert isinstance(result, ConfigurationRejected)
    assert result.error.code == "group_instance_changed"
    assert await permissions.list_all_group_permissions() == ()
    assert await DatabaseEventStream(database).list_after(0, 100) == []


def _assignment(group: GroupInstance, revision: int, mode: str) -> dict[str, object]:
    return {
        "operation": "patch_group_grant", **group.model_dump(),
        "patch": {
            "operation": "patch_connectors",
            "capabilities": [{
                "connector_id": "inventory", "capability_kind": "tool", "capability_key": "listItems", "permission_status": "enabled",
            }],
            "exposures": [{"connector_id": "inventory", "expected_revision": revision, "mode": mode}],
        },
    }


@pytest.mark.asyncio
async def test_downstream_groups_share_one_revision_and_stale_last_identity_rolls_back(database: Database) -> None:
    mutation = _mutation(database)
    first = await register_group_instance(database, "engineering")
    second = await register_group_instance(database, "sales")
    other = await register_group_instance(database, "support")

    async def apply(*operations: dict[str, object]) -> ConfigurationResult:
        return await mutation.upsert(UpsertConnectorConfiguration(
            principal=AdministratorPrincipal(memberships=("umbod-administrators",)),
            connector=ConnectorReference(connector_kind="downstream_mcp", connector_id="inventory"),
            desired_state=ConnectorDesiredState.model_validate({"operations": operations}),
        ))

    baseline = await apply(_assignment(other, 0, "deferred"))
    assert isinstance(baseline, ConfigurationSucceeded)
    events = DatabaseEventStream(database)
    before = await events.list_after(0, 100)
    enable = {
        "operation": "set_capability_activation", "capability_kind": "tool",
        "capability_key": "listItems", "activation_status": "enabled",
    }
    one = _assignment(first, 1, "code_mode")
    two = _assignment(second, 1, "deferred")
    rejected = await apply(enable, one, {**two, "instance_id": first.instance_id})
    assert isinstance(rejected, ConfigurationRejected)
    assert rejected.error.code == "group_instance_changed"
    assert await apply() == baseline
    assert await events.list_after(0, 100) == before

    updated = await apply(enable, one, two)
    assert isinstance(updated, ConfigurationSucceeded)
    assert updated.state.exposure.model_dump() == {
        "revision": 2, "policy": {"mode": "direct", "groups": {
            "engineering": {"mode": "code_mode"}, "sales": {"mode": "deferred"}, "support": {"mode": "deferred"},
        }},
    }
    assert updated.state.capabilities[0].activation_status == "enabled"
    assert {group.group_id: group.capabilities[0].status for group in updated.state.group_permissions} == {
        "engineering": "enabled", "sales": "enabled", "support": "enabled",
    }
    changes = await events.list_after(before[-1].sequence, 100)
    assert sum(entry.event.event_type == "mcp.provider_exposure.changed" for entry in changes) == 1
    assert await apply() == updated
