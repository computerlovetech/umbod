from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
)
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, ManagedHttpTargetDeclaration, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
    EffectivePortablePin,
    PinnedPortableHttpTargets,
    PinnedPortableSourceUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedConnectorRow,
)
from umbod.core.persistence import Database, DeleteQuery, Equals, ReadSession, TransactionMode

pytestmark = pytest.mark.asyncio

type PinnedRead = Callable[[DatabasePinnedPortableSourceReader, UUID], Awaitable[object]]

_SOURCE_READ = pytest.param(DatabasePinnedPortableSourceReader.read_pinned_source, id="source")
_BUNDLE_READ = pytest.param(DatabasePinnedPortableSourceReader.read_pinned_bundle, id="bundle")
_READS = (
    pytest.param(DatabasePinnedPortableSourceReader.read_pinned_http_targets, id="http-targets"),
    _SOURCE_READ,
    _BUNDLE_READ,
)

_TARGET = ManagedHttpTargetDeclaration(target_id="tracker", description="Read issues")
_PROFILE = "portable-profile"


async def _submit_pin(database: Database, source: str) -> tuple[UUID, DraftReceipt]:
    author = DraftAuthor("test-issuer", "author")
    receipt = DraftReceipt(uuid4(), uuid4(), sha256(b"pinned source").hexdigest())
    await DatabaseDraftStore(database).create(AdministratorDraftAuthor(author), DraftRevision(receipt, source))
    submission = PortableConnectorSubmission(receipt, _PROFILE, InactiveConnectorSnapshot(
        declared_connector_id="connector",
        display_name="Connector",
        description="Catalog summary",
        configuration_schema_json="{}",
        tools=(),
        capability_description="Read issue summaries",
        http_targets=(_TARGET,),
    ), author)
    submitted = await DatabaseManagedConnectorStore(database).submit(submission)
    return submitted.connector_id, receipt


@pytest_asyncio.fixture
async def invalid_source_pin(catalog_database: Database) -> tuple[UUID, DraftReceipt]:
    return await _submit_pin(catalog_database, "corrupted source")


@pytest.mark.parametrize("operation", _READS)
async def test_pinned_read_reports_missing_connector(catalog_database: Database, operation: PinnedRead) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await operation(DatabasePinnedPortableSourceReader(catalog_database), uuid4())


@pytest.mark.parametrize("operation", _READS)
async def test_pinned_read_reports_unavailable_pin_for_existing_connector(
    catalog_database: Database, managed_connector: ManagedConnectorRow, operation: PinnedRead,
) -> None:
    with pytest.raises(PinnedPortableSourceUnavailable):
        await operation(DatabasePinnedPortableSourceReader(catalog_database), UUID(managed_connector.connector_id))


async def test_http_targets_read_only_requires_the_pinned_revision_digest_metadata(
    catalog_database: Database, invalid_source_pin: tuple[UUID, DraftReceipt],
) -> None:
    connector_id, receipt = invalid_source_pin
    result = await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_http_targets(connector_id)
    assert result == PinnedPortableHttpTargets(EffectivePortablePin(receipt, _PROFILE), (_TARGET,))


@pytest.mark.parametrize("operation", (_SOURCE_READ, _BUNDLE_READ))
async def test_pinned_source_and_bundle_reject_source_bytes_with_a_mismatched_digest(
    catalog_database: Database, invalid_source_pin: tuple[UUID, DraftReceipt], operation: PinnedRead,
) -> None:
    connector_id, _ = invalid_source_pin
    with pytest.raises(PinnedPortableSourceUnavailable):
        await operation(DatabasePinnedPortableSourceReader(catalog_database), connector_id)


@pytest.mark.parametrize("operation", (_SOURCE_READ, _BUNDLE_READ))
async def test_pinned_source_encoding_failure_reports_catalog_unavailable(
    catalog_database: Database, operation: PinnedRead,
) -> None:
    connector_id, _ = await _submit_pin(catalog_database, "\ud800")
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabasePinnedPortableSourceReader(catalog_database), connector_id)
    assert not str(failure.value)


@pytest.mark.parametrize("missing_evidence", ("inventory", "description"))
async def test_pinned_bundle_requires_saved_snapshot_evidence(
    catalog_database: Database, missing_evidence: Literal["inventory", "description"],
) -> None:
    connector_id, _ = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        if missing_evidence == "inventory":
            await session.delete(MANAGED_TOOL_CATALOG_TABLE, DeleteQuery(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, str(connector_id))))
        else:
            await session.delete(MANAGED_CAPABILITY_DESCRIPTION_TABLE, DeleteQuery(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, str(connector_id))))

    with pytest.raises(PinnedPortableSourceUnavailable):
        await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_bundle(connector_id)


@pytest.mark.parametrize("operation", _READS)
@pytest.mark.usefixtures("failing_catalog_read")
async def test_pinned_lookup_or_exit_failure_takes_precedence_over_unavailable_pin(
    catalog_database: Database, managed_connector: ManagedConnectorRow, operation: PinnedRead,
) -> None:
    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabasePinnedPortableSourceReader(catalog_database), UUID(managed_connector.connector_id))
    assert not str(failure.value)


@pytest.mark.parametrize("operation", _READS)
@pytest.mark.parametrize("exit_error", (PinnedPortableSourceUnavailable, CancelledError))
async def test_pinned_read_session_exit_takes_precedence_over_a_missing_connector(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch, operation: PinnedRead, exit_error: type[BaseException],
) -> None:
    read_session = catalog_database.read_session
    error = exit_error()

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise error

    monkeypatch.setattr(catalog_database, "read_session", failing_read_session)
    expected = CancelledError if exit_error is CancelledError else ManagedCatalogUnavailable
    with pytest.raises(expected) as failure:
        await operation(DatabasePinnedPortableSourceReader(catalog_database), uuid4())
    if exit_error is CancelledError:
        assert failure.value is error
