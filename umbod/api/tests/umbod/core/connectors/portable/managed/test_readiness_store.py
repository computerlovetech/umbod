from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from umbod.core.connectors.portable.drafts.schema import SHARED_DRAFT_TABLE
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.portable.managed.readiness_ports import PortableReadinessMissing
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.managed.schema import (
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    ManagedConfigurationRow,
    ManagedConnectorRow,
    ManagedReadinessKey,
    ManagedReadinessRow,
    ManagedValues,
)
from umbod.core.persistence import Database, InsertCommand, Query, ReadSession, Table, TransactionMode, UpsertCommand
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
@pytest.mark.usefixtures("failing_catalog_read")
async def test_readiness_read_lookup_or_exit_failure_is_catalog_unavailable(
    catalog_database: Database, operation: ReadinessRead, _expected: object,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabaseManagedPortableReadinessStore(catalog_database), uuid4())
    assert not str(failure.value)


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
                    raise PinnedPortableSourceUnavailable()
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
