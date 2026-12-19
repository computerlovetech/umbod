from asyncio import CancelledError
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from hashlib import sha256
from typing import Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.support.portable_inventory import http_inventory
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
)
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore, ManagedConnectorReceipt
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
    EffectivePortablePin,
    PinnedTargets,
    PinnedPortableSourceUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_HTTP_TARGET_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedActiveRevision,
    ManagedConnectorRow,
    ManagedTargetRow,
    ManagedToolCatalogRow,
)
from umbod.core.persistence import (
    Database,
    DeleteQuery,
    Equals,
    InsertCommand,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    ReadSession,
    TransactionMode,
)

pytestmark = pytest.mark.asyncio

type PinnedRead = Callable[[DatabasePinnedPortableSourceReader, UUID], Awaitable[object]]

_SOURCE_READ = pytest.param(DatabasePinnedPortableSourceReader.read_pinned_source, id="source")
_BUNDLE_READ = pytest.param(DatabasePinnedPortableSourceReader.read_pinned_bundle, id="bundle")
_HTTP_TARGETS_READ = pytest.param(DatabasePinnedPortableSourceReader.read_pinned_targets, id="http-targets")
_READS = (_HTTP_TARGETS_READ, _SOURCE_READ, _BUNDLE_READ)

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
        targets=http_inventory(_TARGET),
    ), author)
    submitted = await DatabaseManagedConnectorStore(database).submit(submission)
    assert isinstance(submitted, ManagedConnectorReceipt)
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
    result = await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_targets(connector_id)
    assert result == PinnedTargets(EffectivePortablePin(receipt, _PROFILE), http_inventory(_TARGET))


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
    _assert_sanitized(failure.value)


@pytest.mark.parametrize("operation", _READS)
async def test_pinned_read_reports_corrupt_active_revision_identity(
    catalog_database: Database, operation: PinnedRead,
) -> None:
    connector_id, receipt = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_ACTIVE_REVISION_TABLE, InsertCommand(row=ManagedActiveRevision(
            connector_id=str(connector_id), revision_id="invalid revision id",
            source_sha256=receipt.source_sha256, profile_id=_PROFILE,
        )))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabasePinnedPortableSourceReader(catalog_database), connector_id)
    _assert_sanitized(failure.value)


@pytest.mark.parametrize("operation", (_HTTP_TARGETS_READ, _BUNDLE_READ))
async def test_pinned_read_reports_corrupt_http_target_declaration(
    catalog_database: Database, operation: PinnedRead,
) -> None:
    connector_id, receipt = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_HTTP_TARGET_TABLE, InsertCommand(row=ManagedTargetRow(
            connector_id=str(connector_id), revision_id=str(receipt.revision_id),
            target_id="invalid target id", description="Private persisted description",
        )))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await operation(DatabasePinnedPortableSourceReader(catalog_database), connector_id)
    _assert_sanitized(failure.value)


@pytest.mark.parametrize("mapping", ["X-API-Key", {}, {"key": "Host"}, {"a": "X-Key", "b": "x-key"}])
async def test_pinned_target_accepts_legacy_header_but_rejects_invalid_mappings(
    catalog_database: Database, mapping: str | dict[str, str],
) -> None:
    connector_id, _ = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(MANAGED_TOOL_CATALOG_TABLE, DeleteQuery(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, str(connector_id))))
        await session.insert(MANAGED_TOOL_CATALOG_TABLE, InsertCommand(row=ManagedToolCatalogRow(
            connector_id=str(connector_id), tool_keys={"tools": [], "token_headers": {"tracker": mapping}},
        )))
    reader = DatabasePinnedPortableSourceReader(catalog_database)
    if isinstance(mapping, str):
        pinned = await reader.read_pinned_targets(connector_id)
        assert pinned.targets.for_kind(HTTP_INVENTORY).declarations[0].token_headers == {"default": "X-API-Key"}
    else:
        with pytest.raises(PinnedPortableSourceUnavailable):
            await reader.read_pinned_targets(connector_id)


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
    if missing_evidence == "inventory":
        with pytest.raises(PinnedPortableSourceUnavailable):
            await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_targets(connector_id)


def _assert_sanitized(failure: ManagedCatalogUnavailable) -> None:
    assert not str(failure)
    assert failure.__cause__ is None
    assert failure.__context__ is None


@pytest.fixture(params=("enter", "lookup", "exit"))
def inject_pinned_read_failure(
    catalog_database: Database, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> Callable[[BaseException], None]:
    read_session = catalog_database.read_session

    def inject(error: BaseException) -> None:
        @asynccontextmanager
        async def failing_read_session() -> AsyncIterator[ReadSession]:
            if request.param == "enter":
                raise error
            async with read_session() as session:
                if request.param == "lookup":
                    monkeypatch.setattr(session, "find_one", AsyncMock(side_effect=error))
                yield session
            if request.param == "exit":
                raise error

        monkeypatch.setattr(catalog_database, "read_session", failing_read_session)

    return inject


@pytest.mark.parametrize("make_error", (
    pytest.param(partial(PersistenceBusyError, "Private persistence failure"), id="busy"),
    pytest.param(partial(PersistenceOperationError, "Private persistence failure"), id="operation"),
    pytest.param(partial(PersistenceDecodingError, "table", "field", ValueError("Private persisted value")), id="decoding"),
))
async def test_pinned_read_reports_persistence_failure_instead_of_missing_connector(
    catalog_database: Database, inject_pinned_read_failure: Callable[[BaseException], None],
    make_error: Callable[[], Exception],
) -> None:
    inject_pinned_read_failure(make_error())

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_source(uuid4())
    _assert_sanitized(failure.value)


async def test_pinned_read_reports_persistence_failure_instead_of_unavailable_pin(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
    inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    inject_pinned_read_failure(PersistenceOperationError("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_source(UUID(managed_connector.connector_id))
    _assert_sanitized(failure.value)


async def test_pinned_read_propagates_unexpected_failure(
    catalog_database: Database, inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    error = ValueError("Unexpected programming error")
    inject_pinned_read_failure(error)

    with pytest.raises(ValueError, match=r"^Unexpected programming error$") as failure:
        await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_source(uuid4())
    assert failure.value is error


async def test_pinned_read_preserves_cancellation(
    catalog_database: Database, inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    error = CancelledError()
    inject_pinned_read_failure(error)

    with pytest.raises(CancelledError) as failure:
        await DatabasePinnedPortableSourceReader(catalog_database).read_pinned_source(uuid4())
    assert failure.value is error
