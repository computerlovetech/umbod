from typing import Any, Protocol

from pydantic import SecretStr

from umbod.core.configuration import ConnectorCurrentConfigurationStore
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.publishing import ConnectorPublishingStore
from umbod.mcp.proxies import Model


class ConnectorRuntimeState(Model):
    connector_id: str
    display_name: str | None = None
    available: bool
    published: bool
    configuration: dict[str, object] | None = None


class ConnectorRuntimeStateReader(Protocol):
    async def list_connector_runtime_states(self) -> list[ConnectorRuntimeState]: ...


class StoreBackedConnectorRuntimeStateReader:
    def __init__(
        self,
        connector_registry: ConnectorRegistry,
        configuration_store: ConnectorCurrentConfigurationStore,
        publishing_store: ConnectorPublishingStore,
    ) -> None:
        self._connector_registry = connector_registry
        self._configuration_store = configuration_store
        self._publishing_store = publishing_store

    async def get_connector_runtime_state(
        self, connector_id: str
    ) -> ConnectorRuntimeState | None:
        definition = self._connector_registry.get_connector_definition(
            connector_id,
            ConnectorDefinitionFilter(availability="registered"),
        )
        if definition is None:
            return None
        configuration = await self._configuration_store.get_current_configuration(connector_id)
        serialized_configuration = (
            None if configuration is None else self._dump_configuration(configuration)
        )
        return ConnectorRuntimeState(
            connector_id=connector_id,
            display_name=definition.metadata.display_name,
            available=definition.available,
            published=await self._publishing_store.is_published(connector_id),
            configuration=serialized_configuration,
        )

    async def list_connector_runtime_states(self) -> list[ConnectorRuntimeState]:
        definitions = self._connector_registry.list_connector_definitions(
            ConnectorDefinitionFilter(availability="registered")
        )
        states: list[ConnectorRuntimeState] = []
        for definition in definitions:
            state = await self.get_connector_runtime_state(definition.metadata.id)
            if state is not None:
                states.append(state)
        return states

    def _dump_configuration(self, configuration: Model) -> dict[str, object]:
        return {
            key: self._reveal_secret(value)
            for key, value in configuration.model_dump().items()
        }

    def _reveal_secret(self, value: Any) -> object:
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        if isinstance(value, dict):
            return {str(key): self._reveal_secret(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._reveal_secret(item) for item in value]
        return value


SQLiteConnectorRuntimeStateReader = StoreBackedConnectorRuntimeStateReader


class RuntimeConnectorToolReconciler(Protocol):
    def configuration_schema_for_connector(self, connector_id: str) -> type[Model] | None: ...

    async def reconcile_all(self) -> None: ...


class ConnectorRuntimeStateSynchronizer:
    def __init__(
        self,
        *,
        reader: ConnectorRuntimeStateReader,
        configuration_store: ConnectorCurrentConfigurationStore,
        publishing_store: ConnectorPublishingStore,
        tool_registry: RuntimeConnectorToolReconciler,
        shared_stores: bool,
    ) -> None:
        self._reader = reader
        self._configuration_store = configuration_store
        self._publishing_store = publishing_store
        self._tool_registry = tool_registry
        self._shared_stores = shared_stores

    async def sync_all(self) -> None:
        states = await self._reader.list_connector_runtime_states()
        if not self._shared_stores:
            for state in states:
                await self._sync_configuration(state)
                await self._sync_publication(state)
        await self._tool_registry.reconcile_all()

    async def _sync_configuration(self, state: ConnectorRuntimeState) -> None:
        schema = self._tool_registry.configuration_schema_for_connector(state.connector_id)
        if schema is None:
            return
        if state.configuration is None:
            await self._configuration_store.delete_current_configuration(state.connector_id)
            return
        await self._configuration_store.save_current_configuration(
            state.connector_id,
            schema.model_validate(state.configuration),
        )

    async def _sync_publication(self, state: ConnectorRuntimeState) -> None:
        if state.published:
            await self._publishing_store.publish_connector(state.connector_id)
        else:
            await self._publishing_store.unpublish_connector(state.connector_id)
