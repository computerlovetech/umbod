from collections.abc import Callable
from uuid import UUID, uuid4

import pytest

from umbod.core.connectors.portable.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    ManagedCapabilityDescriptionRow,
    ManagedConnectorRow,
)
from umbod.core.persistence import (
    Database,
    InsertCommand,
    PersistenceDecodingError,
    PersistenceOperationError,
    TransactionMode,
)

pytestmark = pytest.mark.asyncio


async def test_description_read_of_a_missing_connector_raises_not_found(catalog_database: Database) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())


async def test_description_read_failure_is_not_reported_as_a_missing_connector(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(PersistenceOperationError("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())

    assert not str(failure.value)


async def test_description_read_with_a_persisted_row_decoding_failure_is_unavailable(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(
        PersistenceDecodingError("portable_managed_connectors", "description", ValueError("Invalid text")),
    )

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())


async def test_description_read_does_not_hide_unexpected_errors(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(ValueError("Invalid query"))

    with pytest.raises(ValueError, match="Invalid query"):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())


async def test_missing_authored_description_is_unavailable(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(UUID(managed_connector.connector_id))


async def test_invalid_authored_description_is_unavailable(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    await _save_description(catalog_database, managed_connector.connector_id, " ")

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(UUID(managed_connector.connector_id))


async def test_authored_description_is_returned_instead_of_the_catalog_summary(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    await _save_description(catalog_database, managed_connector.connector_id, "Authored description")

    result = await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(UUID(managed_connector.connector_id))

    assert result == "Authored description"


async def _save_description(database: Database, connector_id: str, description: str) -> None:
    row = ManagedCapabilityDescriptionRow(connector_id=connector_id, description=description)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CAPABILITY_DESCRIPTION_TABLE, InsertCommand(row=row))
