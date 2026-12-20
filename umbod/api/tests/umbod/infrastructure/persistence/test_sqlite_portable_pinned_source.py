from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.portable_inventory import http_inventory
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, DraftRevision,
)
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.pinned_source import (
    DatabasePinnedPortableSourceReader,
    PinnedPortableSource,
    PinnedPortableSourceUnavailable,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound
from umbod.core.connectors.portable.drafts.schema import REVISION_TABLE
from umbod.core.connectors.portable.drafts.queries import revision_filter
from umbod.core.persistence import DeleteQuery, TransactionMode


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("test-issuer", "author"))


def _revision(draft_id: UUID, source: str) -> DraftRevision:
    return DraftRevision(DraftReceipt(draft_id, uuid4(), sha256(source.encode()).hexdigest()), source)


def _submission(revision: DraftReceipt) -> PortableConnectorSubmission:
    return PortableConnectorSubmission(
        revision, "portable-profile", InactiveConnectorSnapshot(
            declared_connector_id="greeting", display_name="Greeting", description="A greeting",
            capability_description="Greet the caller",
            tools=(), configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
            targets=http_inventory(),
        ),
        submitted_by=_AUTHOR.author,
    )


@pytest.mark.asyncio
async def test_managed_source_uses_the_submitted_revision_after_draft_head_changes(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        pinned = _revision(uuid4(), "pinned source")
        head = _revision(pinned.receipt.draft_id, "new source")
        drafts = DatabaseDraftStore(runtime.database)
        managed = DatabaseManagedConnectorStore(runtime.database)
        await drafts.create(_AUTHOR, pinned)
        submitted = await managed.submit(_submission(pinned.receipt))
        assert isinstance(submitted, ManagedConnectorReceipt)
        saved = await drafts.append(_AUTHOR, pinned.receipt.revision_id, head)
        assert saved == head.receipt

        reader = DatabasePinnedPortableSourceReader(runtime.database)
        assert (await reader.read_pinned_bundle(submitted.connector_id)).source == PinnedPortableSource(
            pinned.source, pinned.receipt.source_sha256,
        )
        with pytest.raises(ManagedConnectorNotFound):
            await reader.read_pinned_bundle(uuid4())
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize("revision_exists", [False, True], ids=["missing", "digest-mismatch"])
@pytest.mark.asyncio
async def test_missing_or_changed_managed_source_fails_closed(tmp_path: Path, revision_exists: bool) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "portable.sqlite")
    try:
        pinned = _revision(uuid4(), "pinned source")
        stored = DraftRevision(pinned.receipt, "different source with the pinned digest stored against it")
        await DatabaseDraftStore(runtime.database).create(_AUTHOR, stored)
        submitted = await DatabaseManagedConnectorStore(runtime.database).submit(_submission(pinned.receipt))
        assert isinstance(submitted, ManagedConnectorReceipt)
        if not revision_exists:
            async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                await session.delete(REVISION_TABLE, DeleteQuery(revision_filter(str(pinned.receipt.draft_id), str(pinned.receipt.revision_id))))
        with pytest.raises(PinnedPortableSourceUnavailable):
            await DatabasePinnedPortableSourceReader(runtime.database).read_pinned_bundle(submitted.connector_id)
    finally:
        await runtime.shutdown()
