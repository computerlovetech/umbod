import pytest

from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor, DraftAuthor, DraftReadUnavailable, DraftValidationSummary, NoDraftValidation, SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.drafts.schema import REVISION_TABLE, RevisionKey, RevisionRow
from umbod.core.connectors.sdk.source import encode_source, make_source, source_digest
from umbod.core.persistence import Database, TransactionMode, UpsertCommand

pytestmark = pytest.mark.asyncio

_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://example.test", "author"))
_SOURCE = make_source("import local_data\r\n", {"local_data.py": "name = 'æ'\r\n", "notes.json": "opaque\n"})


@pytest.mark.parametrize("damage", ["asset", "truncated", "digest"])
async def test_corruption_blocks_both_source_reads_without_disclosing_content(
    drafts: SdkConnectorDrafts, draft_database: Database, damage: str,
) -> None:
    receipt = await drafts.create(_AUTHOR, _SOURCE)
    key = RevisionKey(draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id))
    encoded = encode_source(_SOURCE)
    damaged = {"asset": encoded.replace("opaque", "private"), "truncated": encoded[:-1], "digest": encoded}
    row = RevisionRow(
        draft_id=key.draft_id, revision_id=key.revision_id, source=damaged[damage],
        source_sha256="notes.json" if damage == "digest" else receipt.source_sha256,
    )
    async with draft_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(REVISION_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(DraftReadUnavailable) as head:
        await drafts.read_draft(_AUTHOR, receipt.draft_id)
    with pytest.raises(DraftReadUnavailable) as revision:
        await drafts.read_revision(_AUTHOR, receipt.draft_id, receipt.revision_id)
    assert "notes.json" not in repr((head.value, revision.value))
    if damage == "digest":
        with pytest.raises(DraftReadUnavailable):
            await drafts.list_drafts(_AUTHOR, 1, None)
    else:
        page = await drafts.list_drafts(_AUTHOR, 1, None)
        assert page.drafts[0].source_sha256 == receipt.source_sha256
        assert "notes.json" not in repr(page)


@pytest.mark.parametrize("replace_digest", [False, True])
async def test_validation_cannot_be_recorded_after_asset_replacement(
    drafts: SdkConnectorDrafts, draft_database: Database, replace_digest: bool,
) -> None:
    receipt = await drafts.create(_AUTHOR, _SOURCE)
    key = RevisionKey(draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id))
    replacement = make_source("import local_data\r\n", {"local_data.py": "name = 'æ'\r\n", "notes.json": "changed"})
    row = RevisionRow(
        draft_id=key.draft_id, revision_id=key.revision_id, source=encode_source(replacement),
        source_sha256=source_digest(replacement).hex() if replace_digest else receipt.source_sha256,
    )
    async with draft_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(REVISION_TABLE, UpsertCommand(key=key, row=row))

    with pytest.raises(DraftReadUnavailable):
        await drafts.record_validation(_AUTHOR, receipt, DraftValidationSummary("valid", "profile"))
    assert (await drafts.list_drafts(_AUTHOR, 1, None)).drafts[0].validation == NoDraftValidation()
