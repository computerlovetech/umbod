from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from umbod.core.persistence import AllFields, Database, DatabaseSession, InsertCommand, Query, ReadSession, TransactionMode, Unordered, UpsertCommand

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
from .queries import draft_metadata, revision_filter, shared_draft, shared_drafts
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
        async with self._read() as session:
            await shared_draft(session, draft_id)
            row = await session.find_one(
                REVISION_TABLE, Query(revision_filter(str(draft_id), str(revision_id)), AllFields(), Unordered())
            )
            if row is None:
                raise DraftRevisionNotFound("Draft or revision not found")
            return DraftRevision(DraftReceipt(draft_id, revision_id, row.source_sha256), row.source)

    async def list_drafts(
        self, author: AdministratorDraftAuthor, limit: int, after_draft_id: UUID | StartOfDraftList
    ) -> DraftPage:
        _administrator_identity(author)
        async with self._read() as session:
            visible = await shared_drafts(session, limit + 1, after_draft_id)
            drafts = []
            for draft in visible[:limit]:
                digest = await session.find_one(
                    REVISION_TABLE,
                    Query(revision_filter(draft.draft_id, draft.head_revision_id), REVISION_DIGEST, Unordered()),
                )
                if digest is None:
                    raise DraftReadUnavailable("Could not read the draft revision")
                drafts.append(await draft_metadata(session, draft, digest.source_sha256))
            next_cursor = drafts[-1].draft_id if len(visible) > limit else EndOfDraftPage()
            return DraftPage(tuple(drafts), next_cursor)

    async def read_draft(self, author: AdministratorDraftAuthor, draft_id: UUID) -> DraftHead:
        _administrator_identity(author)
        async with self._read() as session:
            draft = await shared_draft(session, draft_id)
            head = await session.find_one(
                REVISION_TABLE, Query(revision_filter(draft.draft_id, draft.head_revision_id), AllFields(), Unordered())
            )
            if head is None:
                raise DraftReadUnavailable("Could not read the draft revision")
            return DraftHead(await draft_metadata(session, draft, head.source_sha256), head.source)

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

    @asynccontextmanager
    async def _read(self) -> AsyncIterator[ReadSession]:
        try:
            async with self._database.read_session() as session:
                yield session
        except (DraftRevisionNotFound, DraftReadUnavailable):
            raise
        except Exception:
            raise DraftReadUnavailable("Could not read the draft revision") from None

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[DatabaseSession]:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                yield session
        except (DraftHeadChanged, DraftRevisionNotFound, DraftWriteUnconfirmed):
            raise
        except Exception:
            raise DraftWriteUnconfirmed("Could not confirm the draft write") from None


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
