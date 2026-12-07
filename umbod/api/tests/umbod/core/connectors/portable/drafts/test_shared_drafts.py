from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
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
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    DraftValidationSummary,
    EndOfDraftPage,
    NoDraftValidation,
    PortableConnectorDrafts,
    require_draft_author,
)
from umbod.core.connectors.portable.drafts.schema import (
    DRAFT_ID,
    DRAFT_TABLE,
    REVISION_ACTOR_TABLE,
    REVISION_TABLE,
    REVISION_VALIDATION_TABLE,
    SHARED_DRAFT_TABLE,
    DraftKey,
    DraftRow,
    RevisionActorRow,
    RevisionRow,
    ValidationRow,
)
from umbod.core.persistence import (
    Database, DeleteQuery, Equals, InsertCommand, PersistenceOperationError, ReadSession, TransactionMode,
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
    assert isinstance(second, DraftReceipt)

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
    assert isinstance(second, DraftReceipt)
    await drafts.record_validation(_EDITOR, first.draft_id, first.revision_id, DraftValidationSummary("valid", "older-profile"))

    assert (await drafts.read_draft(_CREATOR, first.draft_id)).metadata.validation == NoDraftValidation()
    summary = DraftValidationSummary("inconclusive", "current-profile")
    await drafts.record_validation(_EDITOR, second.draft_id, second.revision_id, summary)
    assert (await drafts.read_draft(_CREATOR, first.draft_id)).metadata.validation == summary
    assert (await drafts.list_drafts(_CREATOR, 1, None)).drafts[0].validation == summary


async def test_shared_marker_without_a_draft_is_unavailable_not_missing(
    drafts: PortableConnectorDrafts, draft_database: Database,
) -> None:
    draft = await drafts.create(_CREATOR, "source")
    async with draft_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.delete(DRAFT_TABLE, DeleteQuery(Equals(DRAFT_ID, str(draft.draft_id))))

    with pytest.raises(DraftReadUnavailable):
        await drafts.read_revision(_CREATOR, draft.draft_id, draft.revision_id)
    with pytest.raises(DraftReadUnavailable):
        await drafts.read_draft(_CREATOR, draft.draft_id)
    with pytest.raises(DraftReadUnavailable):
        await drafts.list_drafts(_CREATOR, 1, None)


async def test_draft_read_session_failure_takes_precedence_over_a_missing_revision(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = await drafts.create(_CREATOR, "source")
    missing_revision = uuid4()
    with pytest.raises(DraftRevisionNotFound, match=r"^Draft or revision not found$"):
        await drafts.read_revision(_CREATOR, draft.draft_id, missing_revision)

    read_session = draft_database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise PersistenceOperationError("Private draft read failure")

    monkeypatch.setattr(draft_database, "read_session", failing_read_session)
    with pytest.raises(DraftReadUnavailable, match=r"^Could not read the draft revision$") as failure:
        await drafts.read_revision(_CREATOR, draft.draft_id, missing_revision)
    assert failure.value.__suppress_context__


async def test_unrelated_value_error_from_draft_read_propagates(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_read_session() -> AbstractAsyncContextManager[ReadSession]:
        raise ValueError("Invalid query configuration")

    monkeypatch.setattr(draft_database, "read_session", failing_read_session)
    with pytest.raises(ValueError, match=r"^Invalid query configuration$"):
        await drafts.read_draft(_CREATOR, uuid4())


async def test_invalid_persisted_validation_status_is_unavailable(
    drafts: PortableConnectorDrafts, draft_database: Database,
) -> None:
    receipt = await drafts.create(_CREATOR, "source")
    row = ValidationRow.model_construct(
        draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id), status="private invalid status",
        profile_id="profile", issuer=_CREATOR.author.issuer, subject=_CREATOR.author.subject,
    )
    async with draft_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(REVISION_VALIDATION_TABLE, InsertCommand(row=row))

    with pytest.raises(DraftReadUnavailable, match=r"^Could not read the draft revision$") as failure:
        await drafts.read_draft(_CREATOR, receipt.draft_id)
    assert failure.value.__suppress_context__


async def test_invalid_persisted_head_revision_id_is_unavailable(
    drafts: PortableConnectorDrafts, draft_database: Database,
) -> None:
    draft_id = uuid4()
    draft_key = str(draft_id)
    head_id = "invalid private revision ID"
    author = _CREATOR.author
    source = "source"
    draft = DraftRow(draft_id=draft_key, head_revision_id=head_id, issuer=author.issuer, subject=author.subject)
    revision = RevisionRow(
        draft_id=draft_key, revision_id=head_id, source=source, source_sha256=sha256(source.encode()).hexdigest(),
    )
    actor = RevisionActorRow(draft_id=draft_key, revision_id=head_id, issuer=author.issuer, subject=author.subject)
    async with draft_database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=DraftKey(draft_id=draft_key)))
        await session.insert(DRAFT_TABLE, InsertCommand(row=draft))
        await session.insert(REVISION_TABLE, InsertCommand(row=revision))
        await session.insert(REVISION_ACTOR_TABLE, InsertCommand(row=actor))

    with pytest.raises(DraftReadUnavailable, match=r"^Could not read the draft revision$"):
        await drafts.read_draft(_CREATOR, draft_id)


async def test_validation_cannot_be_recorded_for_revision_of_another_draft(drafts: PortableConnectorDrafts) -> None:
    first = await drafts.create(_CREATOR, "first")
    second = await drafts.create(_CREATOR, "second")

    with pytest.raises(DraftRevisionNotFound):
        await drafts.record_validation(_EDITOR, second.draft_id, first.revision_id, DraftValidationSummary("invalid", "profile"))
