from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from umbod.core.connectors.portable.drafts.schema import DRAFT_TABLE, SHARED_DRAFT_TABLE, DraftKey, DraftRow
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.readiness_ports import PortableReadinessMissing
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    ManagedActiveRevision,
    ManagedConfigurationRow,
    ManagedConnectorRow,
    ManagedReadinessKey,
    ManagedReadinessRow,
    ManagedValues,
)
from umbod.core.persistence import (
    Database,
    InsertCommand,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    Table,
    TransactionMode,
    UpsertCommand,
)
from umbod.proxies import PydanticModel

pytestmark = pytest.mark.asyncio

type ReadinessRead = Callable[[DatabaseManagedPortableReadinessStore, UUID], Awaitable[object]]

_READS = (
    pytest.param(DatabaseManagedPortableReadinessStore.is_ready, False, id="readiness"),
    pytest.param(DatabaseManagedPortableReadinessStore.has_authored_description, False, id="description"),
    pytest.param(DatabaseManagedPortableReadinessStore.read_status, "not_configured", id="status"),
    pytest.param(DatabaseManagedPortableReadinessStore.read_ready_configuration, PortableReadinessMissing.NOT_READY, id="configuration"),
)


@pytest_asyncio.fixture
async def configured_connector(catalog_database: Database, managed_connector: ManagedConnectorRow) -> UUID:
    connector_id = managed_connector.connector_id
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONFIGURATION_TABLE, InsertCommand(row=ManagedConfigurationRow(
            connector_id=connector_id, configuration=ManagedValues({}),
        )))
        await session.insert(MANAGED_READINESS_TABLE, InsertCommand(row=ManagedReadinessRow(
            connector_id=connector_id, generation=str(uuid4()), ready=True,
        )))
    return UUID(connector_id)


@pytest.mark.parametrize(("operation", "expected"), _READS)
async def test_readiness_read_reports_absence_only_after_successful_lookup(
    catalog_database: Database, operation: ReadinessRead, expected: object,
) -> None:
    assert await operation(DatabaseManagedPortableReadinessStore(catalog_database), uuid4()) == expected


@pytest.mark.parametrize(("operation", "_expected"), _READS)
async def test_readiness_read_lookup_or_exit_failure_is_catalog_unavailable(
    catalog_database: Database, operation: ReadinessRead, _expected: object,
    inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    inject_catalog_read_failure(PersistenceOperationError("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabaseManagedPortableReadinessStore(catalog_database), uuid4())
    assert not str(failure.value)


async def test_readiness_session_entry_failure_is_catalog_unavailable(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_context = MagicMock()
    session_context.__aenter__.side_effect = PersistenceBusyError("Private persistence failure")
    monkeypatch.setattr(catalog_database, "read_session", MagicMock(return_value=session_context))

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedPortableReadinessStore(catalog_database).read_status(uuid4())


@pytest.mark.parametrize("error_type", (ManagedConnectorNotFound, ValueError))
async def test_readiness_read_does_not_translate_other_failures(
    catalog_database: Database, error_type: type[Exception],
    inject_catalog_read_failure: Callable[[Exception], None],
) -> None:
    error = error_type("Not a persistence failure")
    inject_catalog_read_failure(error)

    with pytest.raises(error_type) as failure:
        await DatabaseManagedPortableReadinessStore(catalog_database).read_status(uuid4())
    assert failure.value is error


async def test_corrupt_saved_generation_is_catalog_unavailable(
    catalog_database: Database, configured_connector: UUID,
) -> None:
    connector_id = str(configured_connector)
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(MANAGED_READINESS_TABLE, UpsertCommand(
            key=ManagedReadinessKey(connector_id=connector_id),
            row=ManagedReadinessRow(connector_id=connector_id, generation="invalid-uuid", ready=True),
        ))

    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedPortableReadinessStore(catalog_database).read_ready_configuration(configured_connector)


async def test_ready_generation_without_a_shared_source_is_not_ready(
    catalog_database: Database, configured_connector: UUID,
) -> None:
    assert not await DatabaseManagedPortableReadinessStore(catalog_database).is_ready(configured_connector)


async def test_corrupt_effective_pin_is_catalog_unavailable(
    catalog_database: Database, configured_connector: UUID, managed_connector: ManagedConnectorRow,
) -> None:
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(DRAFT_TABLE, InsertCommand(row=DraftRow(
            draft_id=managed_connector.draft_id, issuer="https://issuer.example", subject="owner",
            head_revision_id=managed_connector.revision_id,
        )))
        await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=managed_connector.draft_id)))
        await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
            connector_id=str(configured_connector), revision_id="private malformed revision",
            source_sha256=managed_connector.source_sha256, profile_id=managed_connector.profile_id,
        )))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabaseManagedPortableReadinessStore(catalog_database).is_ready(configured_connector)
    assert "private malformed revision" not in str(failure.value)
    assert failure.value.__cause__ is None


async def test_pin_lookup_failure_is_not_reported_as_missing_readiness_evidence(
    catalog_database: Database, configured_connector: UUID, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_session = catalog_database.read_session

    @asynccontextmanager
    async def failing_pin_lookup() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            find_many = session.find_many

            async def fail_shared_draft_read[Row: PydanticModel, Key: PydanticModel, Result: PydanticModel](
                table: Table[Row, Key], query: Query[Row, Result],
            ) -> Sequence[Result]:
                if table is SHARED_DRAFT_TABLE:
                    raise PersistenceDecodingError(SHARED_DRAFT_TABLE.name, "draft_id", ValueError("Invalid draft ID"))
                return await find_many(table, query)

            monkeypatch.setattr(session, "find_many", fail_shared_draft_read)
            yield session

    monkeypatch.setattr(catalog_database, "read_session", failing_pin_lookup)
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedPortableReadinessStore(catalog_database).is_ready(configured_connector)


async def test_readiness_session_exit_preserves_cancellation(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read_session = catalog_database.read_session
    error = CancelledError()

    @asynccontextmanager
    async def cancelled_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise error

    monkeypatch.setattr(catalog_database, "read_session", cancelled_read_session)
    with pytest.raises(CancelledError) as failure:
        await DatabaseManagedPortableReadinessStore(catalog_database).read_status(uuid4())
    assert failure.value is error
