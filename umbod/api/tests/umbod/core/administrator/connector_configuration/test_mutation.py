from typing import Any

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from umbod.core.connectors.downstream_mcp.models import NoAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import CONNECTOR_DEFINITION_TABLE, ConnectorDefinitionStoreService, SaveConnectorDefinition
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.administrator.connector_configuration import (
    AdministratorPrincipal,
    CapabilityPermissionDesiredState,
    ConfigurationResult,
    ConnectorConfigurationMutationWriter,
    ConnectorDesiredState,
    ConnectorReference,
    ReadConnectorConfiguration,
    SetCapabilityActivation,
    SetCapabilityDescription,
    SetCapabilityInvocationPolicy,
    UpdateGroupPermissions,
    UpsertConnectorConfiguration,
)
from umbod.core.capabilities.descriptions.overrides import ConnectorCapabilityDescriptionKey
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.capabilities.descriptions.stores.service import (
    ConnectorCapabilityDescriptionOverrideStoreService,
)
from umbod.core.administrator.connector_configuration.models import SetToolExposure
from umbod.core.administrator.connector_configuration.mutation import (
    CatalogAdministratorConfigurationMutation,
)
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.messaging.stores.event_stream import DatabaseEventStream
from umbod.core.permissions.domain import GroupPermissionSet, UpdateGroupPermissionsRequest
from umbod.core.administrator.connector_configuration.reader import (
    CatalogAdministratorConnectorConfigurationReader,
)
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.core.persistence import DatabaseSession
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults, Exposure, ExposureState, ProviderExposure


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


class FailingPermissionMutation:
    def __init__(self, delegate: GroupPermissionStoreService) -> None:
        self._delegate = delegate

    async def list_group_permissions_in_session(
        self, session: DatabaseSession, group_id: str
    ) -> GroupPermissionSet:
        return await self._delegate.list_group_permissions_in_session(session, group_id)

    async def update_group_permissions_in_session(
        self, session: DatabaseSession, request: Any
    ) -> None:
        await self._delegate.update_group_permissions_in_session(session, request)
        raise RuntimeError("injected persistence failure")


@pytest.mark.asyncio
async def test_mutation_port_rolls_back_prior_writes_when_persistence_fails() -> None:
    runtime = await prepared_inmemory_runtime()
    database = runtime.database
    activations = CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE)
    policies = DatabaseConnectorInvocationPolicyStore(database)
    descriptions = ConnectorCapabilityDescriptionOverrideStoreService(
        database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
    )
    permissions = GroupPermissionStoreService(
        database,
        CONNECTOR_PERMISSION_TABLE,
        CAPABILITY_PERMISSION_TABLE,
    )
    mutation: ConnectorConfigurationMutationWriter = CatalogAdministratorConfigurationMutation(
        database,
        CatalogStore(),
        UnusedResultReader(),
        descriptions,
        FailingPermissionMutation(permissions), ExposureDefaults(),
    )
    await register_group_instance(database, "engineering")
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
                SetToolExposure(
                    operation="set_tool_exposure", expected_revision=0,
                    policy=ProviderExposure(groups={"engineering": Exposure(mode="deferred")}),
                ),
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
                UpdateGroupPermissions(
                    operation="update_group_permissions",
                    group_id="engineering",
                    connector_status="enabled",
                    capabilities=(
                        CapabilityPermissionDesiredState(
                            capability_kind="tool",
                            capability_key="listItems",
                            status="enabled",
                        ),
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(RuntimeError, match="injected persistence failure"):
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


class UnusedPermissionWriter(FailingPermissionMutation):
    async def update_group_permissions_in_session(
        self, session: DatabaseSession, request: UpdateGroupPermissionsRequest
    ) -> None:
        raise AssertionError("unchanged permissions must not be persisted")


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_unknown_group_noop_does_not_persist_group_or_events(revoke: bool) -> None:
    runtime = await prepared_inmemory_runtime()
    database = runtime.database
    catalog = CatalogStore()
    activations = CapabilityActivationStoreService(database, CAPABILITY_ACTIVATION_STATE_TABLE)
    policies = DatabaseConnectorInvocationPolicyStore(database)
    descriptions = ConnectorCapabilityDescriptionOverrideStoreService(
        database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
    )
    permissions = GroupPermissionStoreService(
        database, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
    )
    reader = CatalogAdministratorConnectorConfigurationReader(
        catalog, activations, policies, descriptions, permissions, ExposureStore(database, ExposureDefaults())
    )
    mutation: ConnectorConfigurationMutationWriter = CatalogAdministratorConfigurationMutation(
        database, catalog, reader, descriptions, UnusedPermissionWriter(permissions), ExposureDefaults()
    )
    request = UpsertConnectorConfiguration(
        principal=AdministratorPrincipal(memberships=("umbod-administrators",)),
        connector=ConnectorReference(connector_kind="downstream_mcp", connector_id="inventory"),
        desired_state=ConnectorDesiredState(operations=(UpdateGroupPermissions(
            operation="update_group_permissions", group_id="unknown",
            connector_status="disabled" if revoke else None,
            capabilities=(CapabilityPermissionDesiredState(
                capability_kind="tool", capability_key="listItems", status="disabled",
            ),) if revoke else (),
        ),)),
    )
    assert await mutation.upsert(request) == await reader.read(ReadConnectorConfiguration(
        principal=request.principal, connector=request.connector,
    ))
    assert await permissions.list_all_group_permissions() == ()
    assert await DatabaseEventStream(database).list_after(0, 100) == []
