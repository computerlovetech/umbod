from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, DraftRevision

from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.schema import (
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
        PersistenceDecodingError("sdk_managed_connectors", "description", ValueError("Invalid text")),
    )

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())


async def test_description_read_does_not_hide_unexpected_errors(
    catalog_database: Database, inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(ValueError("Invalid query"))

    with pytest.raises(ValueError, match="Invalid query"):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(uuid4())


@pytest_asyncio.fixture
async def shared_connector_id(catalog_database: Database, managed_connector: ManagedConnectorRow) -> UUID:
    author = AdministratorDraftAuthor(DraftAuthor("test-issuer", "author"))
    receipt = DraftReceipt(UUID(managed_connector.draft_id), UUID(managed_connector.revision_id), managed_connector.source_sha256)
    await DatabaseDraftStore(catalog_database).create(author, DraftRevision(receipt, "probe"))
    return UUID(managed_connector.connector_id)


async def test_description_is_hidden_until_the_submission_has_an_eligible_origin(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
) -> None:
    await _save_description(catalog_database, managed_connector.connector_id, "Authored description")
    with pytest.raises(ManagedConnectorNotFound):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(UUID(managed_connector.connector_id))


async def test_missing_authored_description_is_unavailable(
    catalog_database: Database, shared_connector_id: UUID,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(shared_connector_id)


async def test_invalid_authored_description_is_unavailable(
    catalog_database: Database, shared_connector_id: UUID,
) -> None:
    await _save_description(catalog_database, str(shared_connector_id), " ")

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(shared_connector_id)


async def test_authored_description_is_returned_instead_of_the_catalog_summary(
    catalog_database: Database, shared_connector_id: UUID,
) -> None:
    await _save_description(catalog_database, str(shared_connector_id), "Authored description")

    result = await DatabaseManagedCapabilityDescriptionReader(catalog_database).read(shared_connector_id)

    assert result == "Authored description"


async def _save_description(database: Database, connector_id: str, description: str) -> None:
    row = ManagedCapabilityDescriptionRow(connector_id=connector_id, description=description)
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CAPABILITY_DESCRIPTION_TABLE, InsertCommand(row=row))
