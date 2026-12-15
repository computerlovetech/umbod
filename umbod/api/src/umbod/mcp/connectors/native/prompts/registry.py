from collections.abc import Mapping, Sequence

from fastmcp import FastMCP
from umbod.core.activation import ActivationStore
from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.publishing import (
    ConnectorPublishStateChanged,
    ConnectorPublishingStore,
)
from umbod.core.connectors.native.runtime import ConnectorPromptMapping
from umbod.proxies import Model

from umbod.mcp.connectors.native.prompts.definition import FastMcpConnectorPromptRegistrar
from umbod.core.capabilities import CapabilityIdentity, CapabilityPermissionPolicy, ConnectorStoreCapabilityActivation
from umbod.mcp.connectors.native.availability import NativeCapabilityAccess
from umbod.mcp.connectors.native.prompts.naming import prompt_name


def _identity(mapping: ConnectorPromptMapping) -> CapabilityIdentity:
    return CapabilityIdentity(
        connector_kind="native", connector_id=mapping.connector_id,
        capability_kind="prompt", capability_key=mapping.name,
    )


class RuntimeConnectorPromptRegistry:
    def __init__(
        self,
        mcp: FastMCP,
        *,
        schemas: Mapping[str, type[Model]],
        connector_configuration_store: ConnectorCurrentConfigurationStore,
        connector_publishing_store: ConnectorPublishingStore,
        activation_store: ActivationStore,
        execution_permissions: CapabilityPermissionPolicy,
        connector_prompt_mappings: Sequence[ConnectorPromptMapping],
    ) -> None:
        self._mcp = mcp
        activation = ConnectorStoreCapabilityActivation("native", activation_store)
        self._access = NativeCapabilityAccess(
            schemas, connector_configuration_store, connector_publishing_store,
            activation, activation, execution_permissions,
        )
        self._connector_prompt_mappings = connector_prompt_mappings
        self._registered_prompt_names_by_connector_id: dict[str, set[str]] = {}

    async def reconcile_all(self) -> None:
        for connector_id in self._connector_ids():
            await self.reconcile_connector(connector_id)

    async def reconcile_connector(self, connector_id: str) -> None:
        eligible_prompt_names = await self._eligible_prompt_names(connector_id)
        registered_prompt_names = self._registered_prompt_names_by_connector_id.get(
            connector_id, set()
        )
        for mapping in self._connector_prompt_mappings:
            name = prompt_name(mapping)
            if (
                mapping.connector_id == connector_id
                and name in eligible_prompt_names
                and name not in registered_prompt_names
            ):
                FastMcpConnectorPromptRegistrar().register(
                    self._mcp, mapping, self._access.guarded(_identity(mapping), mapping.operation),
                )
                self._registered_prompt_names_by_connector_id.setdefault(connector_id, set()).add(
                    name
                )
        for name in registered_prompt_names - eligible_prompt_names:
            self._mcp.local_provider.remove_prompt(name)
            self._registered_prompt_names_by_connector_id.setdefault(connector_id, set()).discard(
                name
            )

    async def handle_publish_state_changed(self, event: ConnectorPublishStateChanged) -> None:
        await self.reconcile_connector(event.connector_id)

    def _connector_ids(self) -> set[str]:
        return {mapping.connector_id for mapping in self._connector_prompt_mappings}

    async def _eligible_prompt_names(self, connector_id: str) -> set[str]:
        eligible_names: set[str] = set()
        for mapping in self._connector_prompt_mappings:
            if mapping.connector_id == connector_id and await self._access.discovery.is_available(_identity(mapping)):
                eligible_names.add(prompt_name(mapping))
        return eligible_names
