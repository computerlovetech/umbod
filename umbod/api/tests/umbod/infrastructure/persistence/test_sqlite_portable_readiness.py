from pathlib import Path
from uuid import uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.connectors.portable.managed import (
    DatabaseManagedPortableReadinessStore,
    PortableReadinessMissing,
    SavedConfigurationGeneration,
)
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedConfigurationRow,
    ManagedConnectorRow,
    ManagedStoredTools,
    ManagedToolCatalogRow,
    ManagedValues,
)
from umbod.core.persistence import InsertCommand, TransactionMode
from umbod.infrastructure.connections import UnpooledConnectionProvider
from umbod.infrastructure.connections.sqlite import SQLiteConnectionDriver
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase


@pytest.mark.asyncio
async def test_legacy_saved_configuration_gets_a_durable_generation_without_becoming_ready(tmp_path: Path) -> None:
    path = tmp_path / "portable.sqlite"
    driver = SQLiteConnectionDriver(str(path), create_parent_dirs=True)
    previous = SQLiteDatabase(UnpooledConnectionProvider(driver.connect, driver.close))
    await previous.ensure_schema((MANAGED_CONNECTOR_TABLE, MANAGED_TOOL_CATALOG_TABLE, MANAGED_CONFIGURATION_TABLE))
    connector_id = uuid4()
    async with previous.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=ManagedConnectorRow(
            draft_id=str(uuid4()), connector_id=str(connector_id), revision_id=str(uuid4()), source_sha256="a" * 64,
            profile_id="portable-profile", status="inactive", declared_connector_id="probe", display_name="Probe",
            description="Offline probe", configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
        )))
        assert await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=ManagedToolCatalogRow(
            connector_id=str(connector_id), tool_keys=ManagedStoredTools([]),
        )))
        assert await session.insert(MANAGED_CONFIGURATION_TABLE, InsertCommand(
            row=ManagedConfigurationRow(connector_id=str(connector_id), configuration=ManagedValues({})),
        ))

    upgraded = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedPortableReadinessStore(upgraded.database)
        saved = await store.read_configuration_generation(connector_id)
        assert isinstance(saved, SavedConfigurationGeneration)
        assert saved.values == {}
        assert not await store.is_ready(connector_id)
        assert await store.read_ready_configuration(connector_id) is PortableReadinessMissing.NOT_READY
        assert await store.record_ready(connector_id, saved.generation)
    finally:
        await upgraded.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseManagedPortableReadinessStore(reopened.database)
        assert await store.list_ready_connector_ids() == frozenset({connector_id})
        assert await store.read_ready_configuration(connector_id) == saved
    finally:
        await reopened.shutdown()
