from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from tests.persistence_runtime import create_inmemory_runtime
import pytest
from pydantic import ConfigDict, SecretStr
from umbod.proxies import Model
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from umbod.core.connectors.native.registry import InMemoryConnectorRegistry
from tests.support.connector_plugins import TestConnectorPlugin as test_connector
from umbod.mcp.connectors.native import (
    ConnectorRuntimeState,
    ConnectorRuntimeStateSynchronizer,
    SQLiteConnectorRuntimeStateReader,
)

class SlackAdminConfiguration(Model):
    model_config = ConfigDict(extra='forbid')
    workspace_name: str
    bot_token: SecretStr
    default_channel_id: str

class NestedSecretConfiguration(Model):
    credentials: dict[str, object]

@pytest.mark.asyncio
async def test_sqlite_reader_returns_registered_state_with_revealed_nested_secrets() -> None:
    configuration_store = InMemoryConnectorCurrentConfigurationStore()
    publishing_store = ConnectorPublishingStoreService(create_inmemory_runtime().database, PUBLICATION_STATE_TABLE)
    reader = SQLiteConnectorRuntimeStateReader(InMemoryConnectorRegistry([test_connector.registration()], ['test']), configuration_store, publishing_store)
    await configuration_store.save_current_configuration('test', NestedSecretConfiguration(credentials={'primary': SecretStr('secret'), 'nested': [SecretStr('deeper')]}))
    await publishing_store.publish_connector('test')
    state = await reader.get_connector_runtime_state('test')
    assert state is not None
    assert state.display_name == 'Test Connector'
    assert state.available is True
    assert state.published is True
    assert state.configuration == {'credentials': {'primary': 'secret', 'nested': ['deeper']}}

@pytest.mark.asyncio
async def test_sqlite_reader_lists_registered_connectors() -> None:
    reader = SQLiteConnectorRuntimeStateReader(InMemoryConnectorRegistry([test_connector.registration()], ['test']), InMemoryConnectorCurrentConfigurationStore(), ConnectorPublishingStoreService(create_inmemory_runtime().database, PUBLICATION_STATE_TABLE))
    states = await reader.list_connector_runtime_states()
    assert [state.connector_id for state in states] == ['test']

@pytest.mark.asyncio
async def test_sqlite_reader_returns_none_for_unknown_connector() -> None:
    reader = SQLiteConnectorRuntimeStateReader(InMemoryConnectorRegistry([test_connector.registration()], ['test']), InMemoryConnectorCurrentConfigurationStore(), ConnectorPublishingStoreService(create_inmemory_runtime().database, PUBLICATION_STATE_TABLE))
    assert await reader.get_connector_runtime_state('unknown') is None

class RecordingRuntimeStateReader:
    def __init__(self) -> None:
        self.reads = 0

    async def list_connector_runtime_states(self) -> list[ConnectorRuntimeState]:
        self.reads += 1
        return [
            ConnectorRuntimeState(
                connector_id='slack', available=True, published=True,
                configuration={'workspace_name': 'Acme', 'bot_token': 'xoxb-secret', 'default_channel_id': 'C123'},
            ),
            ConnectorRuntimeState(connector_id='calendar', available=True, published=False),
        ]


class RecordingToolRegistry:
    def __init__(self) -> None:
        self.reconciled_all = False

    def configuration_schema_for_connector(self, connector_id: str) -> type[Model] | None:
        if connector_id == 'slack':
            return SlackAdminConfiguration
        return None

    async def reconcile_all(self) -> None:
        self.reconciled_all = True


@pytest.mark.asyncio
@pytest.mark.parametrize('shared_stores', [True, False])
async def test_bulk_sync_reads_and_reconciles_but_only_copies_between_distinct_stores(shared_stores: bool) -> None:
    configuration_store = InMemoryConnectorCurrentConfigurationStore()
    publishing_store = ConnectorPublishingStoreService(create_inmemory_runtime().database, PUBLICATION_STATE_TABLE)
    await publishing_store.publish_connector('calendar')
    tool_registry = RecordingToolRegistry()
    reader = RecordingRuntimeStateReader()
    synchronizer = ConnectorRuntimeStateSynchronizer(
        reader=reader, configuration_store=configuration_store, publishing_store=publishing_store,
        tool_registry=tool_registry, shared_stores=shared_stores,
    )

    await synchronizer.sync_all()

    assert reader.reads == 1
    assert tool_registry.reconciled_all
    assert await publishing_store.is_published('calendar') is shared_stores
    configuration = await configuration_store.get_current_configuration('slack')
    if shared_stores:
        assert configuration is None
        assert not await publishing_store.is_published('slack')
    else:
        assert isinstance(configuration, SlackAdminConfiguration)
        assert configuration.workspace_name == 'Acme'
        assert await publishing_store.is_published('slack')
