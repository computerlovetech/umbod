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
    Table,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from umbod.proxies import PydanticModel

from ..source import ConnectorSource, InvalidConnectorSource, decode_source, encode_source
from .errors import DraftAuthorRequired, DraftReadUnavailable, DraftWriteUnconfirmed
from .models import (
    AdministratorDraftAuthor,
    DraftAppendResult,
    DraftAuthor,
    DraftHead,
    DraftHeadChanged,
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


class _DraftWrite:
    def __init__(self, session: DatabaseSession) -> None:
        self._session = session
        self.attempted: bool = False

    @property
    def read_session(self) -> ReadSession:
        return self._session

    async def insert[Row: PydanticModel, Key: PydanticModel](
        self, table: Table[Row, Key], command: InsertCommand[Row],
    ) -> None:
        self.attempted = True
        if not await self._session.insert(table, command):
            raise DraftWriteUnconfirmed("Could not confirm the draft write")

    async def upsert[Row: PydanticModel, Key: PydanticModel](
        self, table: Table[Row, Key], command: UpsertCommand[Row, Key],
    ) -> None:
        self.attempted = True
        await self._session.upsert(table, command)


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
        async with self._write() as write:
            await write.insert(DRAFT_TABLE, InsertCommand(row=draft))
            marker = DraftKey(draft_id=draft.draft_id)
            await write.insert(SHARED_DRAFT_TABLE, InsertCommand(row=marker))
            await _insert_revision(write, actor, revision)

    async def append(
        self, author: AdministratorDraftAuthor, expected_revision_id: UUID, revision: DraftRevision,
    ) -> DraftAppendResult:
        actor = _administrator_identity(author)
        async with self._write() as write:
            current = await shared_draft(write.read_session, revision.receipt.draft_id)
            if current.head_revision_id != str(expected_revision_id):
                return DraftHeadChanged()
            await _insert_revision(write, actor, revision)
            await write.upsert(
                DRAFT_TABLE,
                UpsertCommand(
                    key=DraftKey(draft_id=current.draft_id),
                    row=current.model_copy(update={"head_revision_id": str(revision.receipt.revision_id)}),
                ),
            )
        return revision.receipt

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
        self, author: AdministratorDraftAuthor, receipt: DraftReceipt, validation: DraftValidationSummary
    ) -> None:
        actor = _administrator_identity(author)
        key = RevisionKey(draft_id=str(receipt.draft_id), revision_id=str(receipt.revision_id))
        async with self._write() as write:
            revision = require_draft_read(await _find_revision(
                write.read_session, draft_id=receipt.draft_id, revision_id=receipt.revision_id,
            ))
            if revision.receipt != receipt:
                raise DraftReadUnavailable("Saved connector source changed during validation")
            row = ValidationRow(
                draft_id=key.draft_id,
                revision_id=key.revision_id,
                status=validation.status,
                profile_id=validation.profile_id,
                issuer=actor.issuer,
                subject=actor.subject,
            )
            await write.upsert(REVISION_VALIDATION_TABLE, UpsertCommand(key=key, row=row))

    async def _read[T](self, find: Callable[[ReadSession], Awaitable[T | DraftReadFailure]]) -> T:
        try:
            async with self._database.read_session() as session:
                result = await find(session)
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError):
            raise DraftReadUnavailable("Could not read the draft revision") from None
        return require_draft_read(result)

    @asynccontextmanager
    async def _write(self) -> AsyncIterator[_DraftWrite]:
        write: _DraftWrite | None = None
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                write = _DraftWrite(session)
                yield write
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError):
            failure: DraftWriteUnconfirmed | DraftReadUnavailable
            if write is not None and write.attempted:
                failure = DraftWriteUnconfirmed("Could not confirm the draft write")
            else:
                failure = DraftReadUnavailable("Draft storage is unavailable; no write was attempted")
        else:
            return
        try:
            raise failure from None
        finally:
            failure.__context__ = None


async def _find_revision(
    session: ReadSession, *, draft_id: UUID, revision_id: UUID,
) -> DraftRevision | DraftReadFailure:
    draft = await find_shared_draft(session, draft_id)
    if isinstance(draft, DraftReadFailure):
        return draft
    return await find_revision_bytes(session, draft_id, revision_id)


async def find_revision_bytes(
    session: ReadSession, draft_id: UUID, revision_id: UUID,
) -> DraftRevision | DraftReadFailure:
    row = await session.find_one(
        REVISION_TABLE, Query(revision_filter(str(draft_id), str(revision_id)), AllFields(), Unordered()),
    )
    if row is None:
        return DraftReadFailure.NOT_FOUND
    source = _verified_source(row)
    if isinstance(source, DraftReadFailure):
        return source
    return DraftRevision(DraftReceipt(draft_id, revision_id, row.source_sha256), source)


def _verified_source(row: RevisionRow) -> ConnectorSource | DraftReadFailure:
    try:
        return decode_source(row.source, row.source_sha256)
    except InvalidConnectorSource:
        return DraftReadFailure.UNAVAILABLE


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
    source = _verified_source(head)
    if isinstance(source, DraftReadFailure):
        return source
    return DraftHead(metadata, source)


def _administrator_identity(author: AdministratorDraftAuthor) -> DraftAuthor:
    if not isinstance(author, AdministratorDraftAuthor):
        raise DraftAuthorRequired("An administrator author is required")
    return author.author


async def insert_installed_revision(
    session: DatabaseSession, actor: DraftAuthor, revision: DraftRevision, profile_id: str, *, initial: bool,
) -> None:
    write = _DraftWrite(session)
    receipt = revision.receipt
    draft = DraftRow(
        draft_id=str(receipt.draft_id), issuer=actor.issuer, subject=actor.subject, head_revision_id=str(receipt.revision_id),
    )
    if initial:
        await write.insert(DRAFT_TABLE, InsertCommand(row=draft))
    else:
        await write.upsert(DRAFT_TABLE, UpsertCommand(key=DraftKey(draft_id=draft.draft_id), row=draft))
    await _insert_revision(write, actor, revision)
    validation = ValidationRow(
        draft_id=draft.draft_id, revision_id=draft.head_revision_id, status="valid", profile_id=profile_id,
        issuer=actor.issuer, subject=actor.subject,
    )
    await write.insert(REVISION_VALIDATION_TABLE, InsertCommand(row=validation))


async def _insert_revision(write: _DraftWrite, actor: DraftAuthor, revision: DraftRevision) -> None:
    receipt = revision.receipt
    row = RevisionRow(
        draft_id=str(receipt.draft_id),
        revision_id=str(receipt.revision_id),
        source=encode_source(revision.source),
        source_sha256=receipt.source_sha256,
    )
    await write.insert(REVISION_TABLE, InsertCommand(row=row))
    attribution = RevisionActorRow(draft_id=row.draft_id, revision_id=row.revision_id, issuer=actor.issuer, subject=actor.subject)
    await write.insert(REVISION_ACTOR_TABLE, InsertCommand(row=attribution))
