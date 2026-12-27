from asyncio import CancelledError
from base64 import b64encode
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import Literal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
)
from umbod.core.connectors.sdk.source import ConnectorSource, encode_source, make_source, source_digest
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore, ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.icons import read_managed_icons
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader,
    EffectiveSdkPin,
    PinnedTargets,
    PinnedSdkSourceUnavailable,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.sdk.managed.schema import (
    CAPABILITY_DESCRIPTION_CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_HTTP_TARGET_TABLE,
    MANAGED_INVENTORY_CONNECTOR_ID,
    MANAGED_INVENTORY_TABLE,
    ManagedActiveRevision,
    ManagedConnectorRow,
    ManagedTargetRow,
    ManagedInventoryKey,
)
from umbod.core.persistence import (
    AllFields,
    Database,
    DeleteQuery,
    Equals,
    InsertCommand,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

pytestmark = pytest.mark.asyncio

type PinnedRead = Callable[[DatabasePinnedSdkSourceReader, UUID], Awaitable[object]]

_READS = (
    pytest.param(DatabasePinnedSdkSourceReader.read_pinned_targets, id="http-targets"),
    pytest.param(DatabasePinnedSdkSourceReader.read_pinned_bundle, id="bundle"),
)

_TARGET = ManagedHttpTargetDeclaration(target_id="tracker", description="Read issues")
_PROFILE = "sdk-profile"


async def _submit_pin(database: Database, source: ConnectorSource) -> tuple[UUID, DraftReceipt]:
    author = DraftAuthor("test-issuer", "author")
    receipt = DraftReceipt(uuid4(), uuid4(), source_digest(source).hex())
    await DatabaseDraftStore(database).create(AdministratorDraftAuthor(author), DraftRevision(receipt, source))
    submission = SdkConnectorSubmission(receipt, _PROFILE, InactiveConnectorSnapshot(
        declared_connector_id="connector",
        display_name="Connector",
        description="Catalog summary",
        configuration_schema_json="{}",
        capabilities=tool_capabilities("probe", "Probe", {}),
        capability_description="Read issue summaries",
        targets=http_inventory(_TARGET),
    ), author)
    submitted = await DatabaseManagedConnectorStore(database).submit(submission)
    assert isinstance(submitted, ManagedConnectorReceipt)
    return submitted.connector_id, receipt


@pytest_asyncio.fixture
async def invalid_source_pin(
    catalog_database: Database, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> tuple[UUID, DraftReceipt]:
    connector_id, receipt = await _submit_pin(catalog_database, make_source("pinned source", {"message.txt": "original"}))
    await replace_source_bytes(catalog_database, receipt, encode_source(make_source("pinned source", {"message.txt": "altered"})))
    return connector_id, receipt


async def test_icon_batch_omits_missing_absent_and_substituted_sources(
    catalog_database: Database, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    icon = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><circle r="8"/></svg>'
    source = make_source("entry", {"icon.svg": icon})
    valid, _ = await _submit_pin(catalog_database, source)
    plain, _ = await _submit_pin(catalog_database, "entry")
    damaged, receipt = await _submit_pin(catalog_database, source)
    replacement = make_source("entry", {"icon.svg": icon.replace('r="8"', 'r="9"')})
    await replace_source_bytes(catalog_database, receipt, encode_source(replacement))
    async with catalog_database.read_session() as session:
        assert await read_managed_icons(session, ()) == {}
        icons = await read_managed_icons(session, (plain, damaged, valid, uuid4(), valid))
    assert icons == {valid: "data:image/svg+xml;base64," + b64encode(icon.encode()).decode()}


async def test_pinned_bundle_reconstructs_all_reviewed_files(catalog_database: Database) -> None:
    source = make_source("pinned source", {"greeting.py": "name = 'World'", "message.txt": "Hello\r\n"})
    connector_id, receipt = await _submit_pin(catalog_database, source)
    bundle = await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(connector_id)
    assert bundle.source.source == source
    assert bundle.source.source_sha256 == receipt.source_sha256


@pytest.mark.parametrize("operation", _READS)
async def test_pinned_read_reports_missing_connector(catalog_database: Database, operation: PinnedRead) -> None:
    with pytest.raises(ManagedConnectorNotFound):
        await operation(DatabasePinnedSdkSourceReader(catalog_database), uuid4())


@pytest.mark.parametrize("operation", _READS)
async def test_pinned_read_reports_unavailable_pin_for_existing_connector(
    catalog_database: Database, managed_connector: ManagedConnectorRow, operation: PinnedRead,
) -> None:
    with pytest.raises(PinnedSdkSourceUnavailable):
        await operation(DatabasePinnedSdkSourceReader(catalog_database), UUID(managed_connector.connector_id))


async def test_http_targets_read_only_requires_the_pinned_revision_digest_metadata(
    catalog_database: Database, invalid_source_pin: tuple[UUID, DraftReceipt],
) -> None:
    connector_id, receipt = invalid_source_pin
    result = await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_targets(connector_id)
    assert result == PinnedTargets(EffectiveSdkPin(receipt, _PROFILE), http_inventory(_TARGET))


async def test_pinned_bundle_rejects_source_bytes_with_a_mismatched_digest(
    catalog_database: Database, invalid_source_pin: tuple[UUID, DraftReceipt],
) -> None:
    connector_id, _ = invalid_source_pin
    with pytest.raises(PinnedSdkSourceUnavailable):
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(connector_id)


async def test_pinned_source_encoding_failure_rejects_the_bundle(
    catalog_database: Database, replace_source_bytes: Callable[[Database, DraftReceipt, str], Awaitable[None]],
) -> None:
    connector_id, receipt = await _submit_pin(catalog_database, "pinned source")
    await replace_source_bytes(catalog_database, receipt, "\ud800")
    with pytest.raises(PinnedSdkSourceUnavailable):
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(connector_id)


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
        await operation(DatabasePinnedSdkSourceReader(catalog_database), connector_id)
    _assert_sanitized(failure.value)


@pytest.mark.parametrize("operation", _READS)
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
        await operation(DatabasePinnedSdkSourceReader(catalog_database), connector_id)
    _assert_sanitized(failure.value)


@pytest.mark.parametrize("mapping", ["X-API-Key", {}, {"key": "Host"}, {"a": "X-Key", "b": "x-key"}])
async def test_pinned_target_rejects_invalid_header_mappings(
    catalog_database: Database, mapping: str | dict[str, str],
) -> None:
    connector_id, _ = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        row = await session.find_one(MANAGED_INVENTORY_TABLE, Query(
            Equals(MANAGED_INVENTORY_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered(),
        ))
        assert row is not None and isinstance(row.tool_keys, dict)
        damaged = dict(row.tool_keys, token_headers={"tracker": mapping})
        key = ManagedInventoryKey(connector_id=row.connector_id)
        await session.upsert(MANAGED_INVENTORY_TABLE, UpsertCommand(key=key, row=row.model_copy(update={"tool_keys": damaged})))
    reader = DatabasePinnedSdkSourceReader(catalog_database)
    with pytest.raises(PinnedSdkSourceUnavailable):
        await reader.read_pinned_targets(connector_id)


@pytest.mark.parametrize("missing_evidence", ("inventory", "description"))
async def test_pinned_bundle_requires_saved_snapshot_evidence(
    catalog_database: Database, missing_evidence: Literal["inventory", "description"],
) -> None:
    connector_id, _ = await _submit_pin(catalog_database, "pinned source")
    async with catalog_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        if missing_evidence == "inventory":
            await session.delete(MANAGED_INVENTORY_TABLE, DeleteQuery(Equals(MANAGED_INVENTORY_CONNECTOR_ID, str(connector_id))))
        else:
            await session.delete(MANAGED_CAPABILITY_DESCRIPTION_TABLE, DeleteQuery(Equals(CAPABILITY_DESCRIPTION_CONNECTOR_ID, str(connector_id))))

    with pytest.raises(PinnedSdkSourceUnavailable):
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(connector_id)
    if missing_evidence == "inventory":
        with pytest.raises(PinnedSdkSourceUnavailable):
            await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_targets(connector_id)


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
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(uuid4())
    _assert_sanitized(failure.value)


async def test_pinned_read_reports_persistence_failure_instead_of_unavailable_pin(
    catalog_database: Database, managed_connector: ManagedConnectorRow,
    inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    inject_pinned_read_failure(PersistenceOperationError("Private persistence failure"))

    with pytest.raises(ManagedCatalogUnavailable) as failure:
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(UUID(managed_connector.connector_id))
    _assert_sanitized(failure.value)


async def test_pinned_read_propagates_unexpected_failure(
    catalog_database: Database, inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    error = ValueError("Unexpected programming error")
    inject_pinned_read_failure(error)

    with pytest.raises(ValueError, match=r"^Unexpected programming error$") as failure:
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(uuid4())
    assert failure.value is error


async def test_pinned_read_preserves_cancellation(
    catalog_database: Database, inject_pinned_read_failure: Callable[[BaseException], None],
) -> None:
    error = CancelledError()
    inject_pinned_read_failure(error)

    with pytest.raises(CancelledError) as failure:
        await DatabasePinnedSdkSourceReader(catalog_database).read_pinned_bundle(uuid4())
    assert failure.value is error
