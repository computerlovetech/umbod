from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.sdk_inventory import http_inventory, tool_capabilities
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, DraftRevision,
)
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.models import InactiveConnectorSnapshot, ManagedConnectorReceipt, SdkConnectorSubmission
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader,
    PinnedSdkSource,
    PinnedSdkSourceUnavailable,
)
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.connectors.sdk.drafts.schema import REVISION_TABLE, RevisionKey, RevisionRow
from umbod.core.connectors.sdk.drafts.queries import revision_filter
from umbod.core.persistence import DeleteQuery, TransactionMode, UpsertCommand


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("test-issuer", "author"))


def _revision(draft_id: UUID, source: str) -> DraftRevision:
    return DraftRevision(DraftReceipt(draft_id, uuid4(), sha256(source.encode()).hexdigest()), source)


def _submission(revision: DraftReceipt) -> SdkConnectorSubmission:
    return SdkConnectorSubmission(
        revision, "sdk-profile", InactiveConnectorSnapshot(
            declared_connector_id="greeting", display_name="Greeting", description="A greeting",
            capability_description="Greet the caller",
            capabilities=tool_capabilities("probe", "Probe", {}), configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
            targets=http_inventory(),
        ),
        submitted_by=_AUTHOR.author,
    )


@pytest.mark.asyncio
async def test_managed_source_uses_the_submitted_revision_after_draft_head_changes(tmp_path: Path) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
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

        reader = DatabasePinnedSdkSourceReader(runtime.database)
        assert (await reader.read_pinned_bundle(submitted.connector_id)).source == PinnedSdkSource(
            pinned.source, pinned.receipt.source_sha256,
        )
        with pytest.raises(ManagedConnectorNotFound):
            await reader.read_pinned_bundle(uuid4())
    finally:
        await runtime.shutdown()


@pytest.mark.parametrize("revision_exists", [False, True], ids=["missing", "digest-mismatch"])
@pytest.mark.asyncio
async def test_missing_or_changed_managed_source_fails_closed(tmp_path: Path, revision_exists: bool) -> None:
    runtime = await prepared_sqlite_runtime(tmp_path / "sdk.sqlite")
    try:
        pinned = _revision(uuid4(), "pinned source")
        await DatabaseDraftStore(runtime.database).create(_AUTHOR, pinned)
        submitted = await DatabaseManagedConnectorStore(runtime.database).submit(_submission(pinned.receipt))
        assert isinstance(submitted, ManagedConnectorReceipt)
        key = RevisionKey(draft_id=str(pinned.receipt.draft_id), revision_id=str(pinned.receipt.revision_id))
        async with runtime.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            if revision_exists:
                changed = RevisionRow(
                    draft_id=key.draft_id, revision_id=key.revision_id, source="different source",
                    source_sha256=pinned.receipt.source_sha256,
                )
                await session.upsert(REVISION_TABLE, UpsertCommand(key=key, row=changed))
            else:
                await session.delete(REVISION_TABLE, DeleteQuery(revision_filter(key.draft_id, key.revision_id)))
        with pytest.raises(PinnedSdkSourceUnavailable):
            await DatabasePinnedSdkSourceReader(runtime.database).read_pinned_bundle(submitted.connector_id)
    finally:
        await runtime.shutdown()
