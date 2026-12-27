from umbod.core.permissions.factories import create_group_permission_store
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.infrastructure.persistence.inmemory.database import InMemoryDatabase
from umbod.infrastructure.persistence.runtime import SQLitePersistenceReadiness
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation
import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
import aiosqlite
import pytest
import pytest_asyncio
from umbod.core.persistence import PersistenceRuntime
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.config import AppConfig
from messaging.models import MessagingEvent
from umbod.core.messaging import (
    DatabaseEventCheckpointStore,
    DatabaseEventStream,
)

@pytest_asyncio.fixture
async def sqlite_runtime(tmp_path: Path) -> AsyncIterator[PersistenceRuntime]:
    config = AppConfig(connector_store={
        'type': 'sqlite', 'sqlite_path': str(tmp_path / 'parent' / 'runtime.sqlite3')
    }).connector_store
    runtime = ConfiguredPersistenceRuntimeProvider(config).create()
    try:
        yield runtime
    finally:
        await runtime.shutdown()


def test_inmemory_provider_creates_fresh_runtime_state_with_stable_database() -> None:
    config = AppConfig(connector_store={'type': 'inmemory'}).connector_store
    provider = ConfiguredPersistenceRuntimeProvider(config)
    first = provider.create()
    second = provider.create()
    assert isinstance(first.database, InMemoryDatabase)
    assert first.database is first.database
    assert first.database is not second.database

@pytest.mark.asyncio
async def test_persistence_runtime_shutdown_is_idempotent() -> None:
    runtime = ConfiguredPersistenceRuntimeProvider(AppConfig(connector_store={'type': 'inmemory'}).connector_store).create()
    await runtime.shutdown()
    await runtime.shutdown()

def test_sqlite_provider_retains_database_and_preserves_path(tmp_path: Path) -> None:
    database_path = tmp_path / 'parent' / 'runtime.sqlite3'
    config = AppConfig(connector_store={'type': 'sqlite', 'sqlite_path': str(database_path)}).connector_store
    runtime = ConfiguredPersistenceRuntimeProvider(config).create()
    assert isinstance(runtime.database, SQLiteDatabase)
    assert runtime.database is runtime.database

@pytest.mark.asyncio
async def test_inmemory_runtime_readiness_prepares_application_schema() -> None:
    runtime = ConfiguredPersistenceRuntimeProvider(AppConfig(connector_store={'type': 'inmemory'}).connector_store).create()
    await runtime.readiness.ensure_ready()
    stream = DatabaseEventStream(runtime.database)
    event = await stream.append(MessagingEvent(event_type='connector.publication.changed', subject='connector:test'))
    assert event.sequence == 1
    assert await stream.list_after(0, 10) == [event]

@pytest.mark.asyncio
async def test_sqlite_runtime_reports_inaccessible_database_as_startup_failure(tmp_path: Path) -> None:
    database_path = tmp_path / 'database.sqlite3'
    database_path.mkdir()
    config = AppConfig(connector_store={'type': 'sqlite', 'sqlite_path': str(database_path)}).connector_store
    runtime = ConfiguredPersistenceRuntimeProvider(config).create()
    try:
        with pytest.raises(PersistenceStartupError, match=r'^SQLite database could not be made ready$'):
            await runtime.readiness.ensure_ready()
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_sqlite_runtime_readiness_owns_credentials_and_permissions(sqlite_runtime: PersistenceRuntime) -> None:
    from pydantic import SecretStr
    from tests.support.connector_permissions import permission_grants
    from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
    from umbod.core.connectors.downstream_mcp.models import StaticBearerCredentialState
    from umbod.core.connectors.downstream_mcp.stores import ConnectorIdQuery, CredentialFound, SaveCredential

    runtime = sqlite_runtime
    await runtime.readiness.ensure_ready()
    stores = await create_downstream_mcp_stores_for_test("credential-key", runtime.database)
    permission_store = await create_group_permission_store(runtime.database)
    credential = StaticBearerCredentialState(connector_id="shared", bearer_token=SecretStr("private"))
    await stores.credentials.save(SaveCredential(credential=credential))
    await permission_store.update_group_permissions(permission_grants("engineering", ("shared",), ()))
    assert await stores.credentials.get(ConnectorIdQuery(connector_id="shared")) == CredentialFound(credential=credential)
    assert (await permission_store.list_group_permissions("engineering")).connector_ids == ("shared",)
    summaries = await permission_store.list_group_identifiers()
    assert any((summary.group_id == 'engineering' for summary in summaries))

@pytest.mark.asyncio
async def test_sqlite_runtime_readiness_owns_messaging_schema_and_state(sqlite_runtime: PersistenceRuntime) -> None:
    runtime = sqlite_runtime
    await runtime.readiness.ensure_ready()
    stream = DatabaseEventStream(runtime.database)
    checkpoints = DatabaseEventCheckpointStore(runtime.database)
    event = await stream.append(MessagingEvent(event_type='connector.publication.changed', subject='connector:test'))
    await checkpoints.save_last_processed_sequence('consumer', event.sequence)
    assert await stream.list_after(0, 10) == [event]
    assert await checkpoints.get_last_processed_sequence('consumer') == event.sequence

@pytest.mark.asyncio
async def test_sqlite_runtime_eagerly_opens_two_connections_and_reuses_them(
    sqlite_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    connections: list[aiosqlite.Connection] = []
    connect = aiosqlite.connect

    def tracked_connect(*args: object, **kwargs: object) -> aiosqlite.Connection:
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(aiosqlite, 'connect', tracked_connect)
    assert connections == []
    await sqlite_runtime.readiness.ensure_ready()
    assert len(connections) == 2
    stream = DatabaseEventStream(sqlite_runtime.database)
    for _ in range(3):
        event = await stream.append(MessagingEvent(event_type='connector.publication.changed', subject='test'))
        assert await stream.list_after(event.sequence - 1, 1) == [event]
    assert len(connections) == 2
    await sqlite_runtime.shutdown()
    await sqlite_runtime.shutdown()
    for connection in connections:
        with pytest.raises(ValueError, match='no active connection'):
            await connection.execute('SELECT 1')


@pytest.mark.asyncio
async def test_sqlite_readiness_is_concurrent_and_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = 0
    received_databases: list[SQLiteDatabase] = []

    class RecordingSchemaPreparation:
        def __init__(self, database: SQLiteDatabase) -> None:
            received_databases.append(database)

        async def execute(self) -> None:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)

    monkeypatch.setattr('umbod.infrastructure.persistence.runtime.SQLiteCurrentSchemaPreparation', RecordingSchemaPreparation)
    database_path = str(tmp_path / 'runtime.sqlite3')
    database = create_unpooled_sqlite_database(database_path, create_parent_dirs=True)
    readiness = SQLitePersistenceReadiness(database)
    await asyncio.gather(*(readiness.ensure_ready() for _ in range(4)))
    await readiness.ensure_ready()
    assert calls == 1
    assert received_databases == [database]

@pytest.mark.asyncio
async def test_sqlite_readiness_propagates_error_and_can_retry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = 0

    async def execute(_plan: SQLiteCurrentSchemaPreparation) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError('not ready')
    monkeypatch.setattr(SQLiteCurrentSchemaPreparation, 'execute', execute)
    database_path = str(tmp_path / 'runtime.sqlite3')
    readiness = SQLitePersistenceReadiness(create_unpooled_sqlite_database(database_path, create_parent_dirs=True))
    with pytest.raises(RuntimeError, match='not ready'):
        await readiness.ensure_ready()
    await readiness.ensure_ready()
    assert calls == 2
