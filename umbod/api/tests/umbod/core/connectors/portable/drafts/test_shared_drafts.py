from hashlib import sha256
from typing import cast
from uuid import UUID, uuid4

import pytest

from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftAuthorRequired,
    DraftMetadata,
    DraftPage,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    DraftValidationSummary,
    EndOfDraftPage,
    NoDraftValidation,
    PortableConnectorDrafts,
    require_draft_author,
)

pytestmark = pytest.mark.asyncio

_AUTHOR_CONTEXT = CallerContext(
    authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
    subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://first.example"), subject="first"),
)
_CREATOR = AdministratorDraftAuthor(require_draft_author(_AUTHOR_CONTEXT, allow_local_development=False))
_EDITOR = AdministratorDraftAuthor(DraftAuthor("https://first.example", "second"))


async def test_shared_edit_preserves_creator_and_exact_source_by_revision(drafts: PortableConnectorDrafts) -> None:
    original = " original æ\r\n"
    replacement = "\tréplacement\r\n\x00"
    first = await drafts.create(_CREATOR, original)
    second = await drafts.save_revision(_EDITOR, first.draft_id, first.revision_id, replacement)

    head = await drafts.read_draft(_CREATOR, first.draft_id)
    assert head.source == replacement
    assert head.metadata == DraftMetadata(
        first.draft_id,
        "shared",
        second.revision_id,
        sha256(replacement.encode()).hexdigest(),
        _CREATOR.author,
        _EDITOR.author,
        NoDraftValidation(),
    )
    assert await drafts.read_revision(_EDITOR, first.draft_id, first.revision_id) == DraftRevision(first, original)
    assert (await drafts.list_drafts(_EDITOR, 1, None)).drafts == (head.metadata,)


async def test_verified_caller_context_is_not_an_administrator_draft_author(drafts: PortableConnectorDrafts) -> None:
    shared = await drafts.create(_CREATOR, "source")
    with pytest.raises(DraftAuthorRequired):
        await drafts.read_revision(cast(AdministratorDraftAuthor, _AUTHOR_CONTEXT), shared.draft_id, shared.revision_id)


async def _seed_draft(store: DatabaseDraftStore, author: AdministratorDraftAuthor, order: int) -> UUID:
    draft_id = UUID(int=order)
    source = "source"
    await store.create(author, DraftRevision(DraftReceipt(draft_id, uuid4(), sha256(source.encode()).hexdigest()), source))
    return draft_id


async def test_pagination_orders_shared_drafts_by_id_regardless_of_creator(
    draft_store: DatabaseDraftStore, drafts: PortableConnectorDrafts
) -> None:
    highest = await _seed_draft(draft_store, _EDITOR, 6)
    lowest = await _seed_draft(draft_store, _CREATOR, 2)
    middle = await _seed_draft(draft_store, _EDITOR, 4)

    first = await drafts.list_drafts(_CREATOR, 1, None)
    second = await drafts.list_drafts(_CREATOR, 1, lowest)
    final = await drafts.list_drafts(_CREATOR, 1, middle)
    assert tuple((row.draft_id, row.visibility) for page in (first, second, final) for row in page.drafts) == (
        (lowest, "shared"),
        (middle, "shared"),
        (highest, "shared"),
    )
    assert (first.next_after_draft_id, second.next_after_draft_id, final.next_after_draft_id) == (
        lowest, middle, EndOfDraftPage(),
    )
    assert await drafts.list_drafts(_CREATOR, 1, highest) == DraftPage((), EndOfDraftPage())


@pytest.mark.parametrize("limit", [0, 101, True])
async def test_draft_list_rejects_unbounded_page_sizes(drafts: PortableConnectorDrafts, limit: int) -> None:
    with pytest.raises(ValueError, match="Draft page size must be between 1 and 100"):
        await drafts.list_drafts(_CREATOR, limit, None)


async def test_validation_recorded_for_older_revision_does_not_change_head_summary(drafts: PortableConnectorDrafts) -> None:
    first = await drafts.create(_CREATOR, "first")
    second = await drafts.save_revision(_CREATOR, first.draft_id, first.revision_id, "second")
    await drafts.record_validation(_EDITOR, first.draft_id, first.revision_id, DraftValidationSummary("valid", "older-profile"))

    assert (await drafts.read_draft(_CREATOR, first.draft_id)).metadata.validation == NoDraftValidation()
    summary = DraftValidationSummary("inconclusive", "current-profile")
    await drafts.record_validation(_EDITOR, second.draft_id, second.revision_id, summary)
    assert (await drafts.read_draft(_CREATOR, first.draft_id)).metadata.validation == summary
    assert (await drafts.list_drafts(_CREATOR, 1, None)).drafts[0].validation == summary


async def test_validation_cannot_be_recorded_for_revision_of_another_draft(drafts: PortableConnectorDrafts) -> None:
    first = await drafts.create(_CREATOR, "first")
    second = await drafts.create(_CREATOR, "second")

    with pytest.raises(DraftRevisionNotFound):
        await drafts.record_validation(_EDITOR, second.draft_id, first.revision_id, DraftValidationSummary("invalid", "profile"))
