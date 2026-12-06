from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from uuid import UUID, uuid4

import pytest

from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConfigurationWriteUnconfirmed,
    ManagedConnectorNotFound,
)
from umbod.core.connectors.portable.managed.schema import ManagedConnectorRow
from umbod.core.persistence import Database, DatabaseSession, TransactionMode


type CatalogOperation = Callable[[DatabaseManagedConnectorCatalogStore, UUID], Awaitable[object]]

_READ_OPERATIONS = (
    pytest.param(DatabaseManagedConnectorCatalogStore.read_tool_inventory, id="tool-inventory"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_permission_target, id="permission-target"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_configuration, id="configuration"),
    pytest.param(DatabaseManagedConnectorCatalogStore.require_connector, id="require-connector"),
    pytest.param(DatabaseManagedConnectorCatalogStore.read_active_revision_id, id="active-revision-id"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [
    *_READ_OPERATIONS,
    pytest.param(partial(DatabaseManagedConnectorCatalogStore.replace_configuration, values={}), id="replacement"),
])
async def test_catalog_operations_raise_not_found_after_a_successful_lookup_of_a_missing_connector(
    catalog_database: Database, operation: CatalogOperation,
) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await operation(DatabaseManagedConnectorCatalogStore(catalog_database), uuid4())


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", _READ_OPERATIONS)
@pytest.mark.usefixtures("failing_catalog_read")
async def test_catalog_read_failure_is_not_reported_as_a_missing_connector(
    catalog_database: Database, operation: CatalogOperation,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabaseManagedConnectorCatalogStore(catalog_database), uuid4())

    assert not str(failure.value)


@pytest.mark.asyncio
async def test_active_revision_read_is_unavailable_for_a_connector_with_an_invalid_pin(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedConnectorCatalogStore(catalog_database).read_active_revision_id(UUID(managed_connector.connector_id))


@pytest.mark.asyncio
async def test_configuration_write_exit_failure_takes_precedence_over_a_missing_connector(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_session = catalog_database.session

    @asynccontextmanager
    async def failing_write_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with write_session(mode=mode) as session:
            yield session
            raise RuntimeError("Private write failure")

    monkeypatch.setattr(catalog_database, "session", failing_write_session)

    with pytest.raises(ManagedConfigurationWriteUnconfirmed) as failure:
        await DatabaseManagedConnectorCatalogStore(catalog_database).replace_configuration(uuid4(), {})

    assert not str(failure.value)
