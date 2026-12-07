from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from uuid import UUID

from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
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

from .errors import DraftAuthorRequired, DraftHeadChanged, DraftReadUnavailable, DraftRevisionNotFound, DraftWriteUnconfirmed
from .models import (
    AdministratorDraftAuthor,
    DraftAuthor,
    DraftHead,
    DraftPage,
    DraftReceipt,
    DraftRevision,
    DraftValidationSummary,
    EndOfDraftPage,
    StartOfDraftList,
)
from .queries import (
    DraftReadFailure, find_draft_metadata, find_shared_draft, find_shared_drafts, require_draft_read, revision_filter, shared_draft,
)
from .schema import (
    DRAFT_TABLE,
    REVISION_ACTOR_TABLE,
    REVISION_DIGEST,
    REVISION_TABLE,
    REVISION_VALIDATION_TABLE,
    SHARED_DRAFT_TABLE,
    DraftKey,
    DraftRow,
    RevisionActorRow,
    RevisionKey,
    RevisionRow,
    ValidationRow,
)


class DatabaseDraftStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def create(self, author: AdministratorDraftAuthor, revision: DraftRevision) -> None:
        actor = _administrator_identity(author)
        draft = DraftRow(
            draft_id=str(revision.receipt.draft_id),
            issuer=actor.issuer,
            subject=actor.subject,
            head_revision_id=str(revision.receipt.revision_id),
        )
        async with self._write() as session:
            if not await session.insert(DRAFT_TABLE, InsertCommand(row=draft)):
                raise DraftWriteUnconfirmed("Could not confirm the draft write")
            marker = DraftKey(draft_id=draft.draft_id)
            if not await session.insert(SHARED_DRAFT_TABLE, InsertCommand(row=marker)):
                raise DraftWriteUnconfirmed("Could not confirm the draft write")
            await _insert_revision(session, actor, revision)

    async def append(self, author: AdministratorDraftAuthor, expected_revision_id: UUID, revision: DraftRevision) -> None:
        actor = _administrator_identity(author)
        async with self._write() as session:
            current = await shared_draft(session, revision.receipt.draft_id)
            if current.head_revision_id != str(expected_revision_id):
                raise DraftHeadChanged("The draft head has changed")
            await _insert_revision(session, actor, revision)
            await session.upsert(
                DRAFT_TABLE,
                UpsertCommand(
                    key=DraftKey(draft_id=current.draft_id),
                    row=current.model_copy(update={"head_revision_id": str(revision.receipt.revision_id)}),
                ),
            )

    async def read(self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID) -> DraftRevision:
        _administrator_identity(author)
        return await self._read(partial(_find_revision, draft_id=draft_id, revision_id=revision_id))

    async def list_drafts(
        self, author: AdministratorDraftAuthor, limit: int, after_draft_id: UUID | StartOfDraftList
    ) -> DraftPage:
        _administrator_identity(author)
        return await self._read(partial(_find_draft_page, limit=limit, after_draft_id=after_draft_id))

    async def read_draft(self, author: AdministratorDraftAuthor, draft_id: UUID) -> DraftHead:
        _administrator_identity(author)
        return await self._read(partial(_find_draft_head, draft_id=draft_id))

    async def record_validation(
        self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID, validation: DraftValidationSummary
    ) -> None:
        actor = _administrator_identity(author)
        key = RevisionKey(draft_id=str(draft_id), revision_id=str(revision_id))
        async with self._write() as session:
            await shared_draft(session, draft_id)
            revision = await session.find_one(
                REVISION_TABLE, Query(revision_filter(key.draft_id, key.revision_id), REVISION_DIGEST, Unordered())
            )
            if revision is None:
                raise DraftRevisionNotFound("Draft or revision not found")
            row = ValidationRow(
                draft_id=key.draft_id,
                revision_id=key.revision_id,
                status=validation.status,
                profile_id=validation.profile_id,
                issuer=actor.issuer,
                subject=actor.subject,
            )
            await session.upsert(REVISION_VALIDATION_TABLE, UpsertCommand(key=key, row=row))

    async def _read[T](self, find: Callable[[ReadSession], Awaitable[T | DraftReadFailure]]) -> T:
        try:
            async with self._database.read_session() as session:
                result = await find(session)
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError):
            raise DraftReadUnavailable("Could not read the draft revision") from None
        return require_draft_read(result)

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[DatabaseSession]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                yield session
        except (DraftHeadChanged, DraftRevisionNotFound, DraftWriteUnconfirmed):
            raise
        except Exception:
            raise DraftWriteUnconfirmed("Could not confirm the draft write") from None


async def _find_revision(
    session: ReadSession, *, draft_id: UUID, revision_id: UUID,
) -> DraftRevision | DraftReadFailure:
    draft = await find_shared_draft(session, draft_id)
    if isinstance(draft, DraftReadFailure):
        return draft
    row = await session.find_one(
        REVISION_TABLE, Query(revision_filter(str(draft_id), str(revision_id)), AllFields(), Unordered()),
    )
    if row is None:
        return DraftReadFailure.NOT_FOUND
    return DraftRevision(DraftReceipt(draft_id, revision_id, row.source_sha256), row.source)


async def _find_draft_page(
    session: ReadSession, *, limit: int, after_draft_id: UUID | StartOfDraftList,
) -> DraftPage | DraftReadFailure:
    visible = await find_shared_drafts(session, limit + 1, after_draft_id)
    if isinstance(visible, DraftReadFailure):
        return visible
    drafts = []
    for draft in visible[:limit]:
        digest = await session.find_one(
            REVISION_TABLE,
            Query(revision_filter(draft.draft_id, draft.head_revision_id), REVISION_DIGEST, Unordered()),
        )
        if digest is None:
            return DraftReadFailure.UNAVAILABLE
        metadata = await find_draft_metadata(session, draft, digest.source_sha256)
        if isinstance(metadata, DraftReadFailure):
            return metadata
        drafts.append(metadata)
    next_cursor = drafts[-1].draft_id if len(visible) > limit else EndOfDraftPage()
    return DraftPage(tuple(drafts), next_cursor)


async def _find_draft_head(session: ReadSession, *, draft_id: UUID) -> DraftHead | DraftReadFailure:
    draft = await find_shared_draft(session, draft_id)
    if isinstance(draft, DraftReadFailure):
        return draft
    head = await session.find_one(
        REVISION_TABLE, Query(revision_filter(draft.draft_id, draft.head_revision_id), AllFields(), Unordered()),
    )
    if head is None:
        return DraftReadFailure.UNAVAILABLE
    metadata = await find_draft_metadata(session, draft, head.source_sha256)
    if isinstance(metadata, DraftReadFailure):
        return metadata
    return DraftHead(metadata, head.source)


def _administrator_identity(author: AdministratorDraftAuthor) -> DraftAuthor:
    if not isinstance(author, AdministratorDraftAuthor):
        raise DraftAuthorRequired("An administrator author is required")
    return author.author


async def _insert_revision(session: DatabaseSession, actor: DraftAuthor, revision: DraftRevision) -> None:
    receipt = revision.receipt
    row = RevisionRow(
        draft_id=str(receipt.draft_id),
        revision_id=str(receipt.revision_id),
        source=revision.source,
        source_sha256=receipt.source_sha256,
    )
    if not await session.insert(REVISION_TABLE, InsertCommand(row=row)):
        raise DraftWriteUnconfirmed("Could not confirm the draft write")
    attribution = RevisionActorRow(draft_id=row.draft_id, revision_id=row.revision_id, issuer=actor.issuer, subject=actor.subject)
    if not await session.insert(REVISION_ACTOR_TABLE, InsertCommand(row=attribution)):
        raise DraftWriteUnconfirmed("Could not confirm the draft write")
