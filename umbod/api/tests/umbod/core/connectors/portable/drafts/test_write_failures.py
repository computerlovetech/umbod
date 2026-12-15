from asyncio import CancelledError, Event, create_task, current_task, wait_for
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from tests.support.generators import fail_before_yield
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    DraftWriteUnconfirmed,
    PortableConnectorDrafts,
)
from umbod.core.persistence import (
    Database, DatabaseSession, PersistenceBusyError, PersistenceOperationError, TransactionMode,
)

pytestmark = pytest.mark.asyncio

_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://example.test", "admin"))
_PRIVATE = "private storage diagnostic"


def _revision(draft_id: UUID, source: str) -> DraftRevision:
    return DraftRevision(DraftReceipt(draft_id, uuid4(), sha256(source.encode()).hexdigest()), source)


async def _assert_rolled_back(store: DatabaseDraftStore, original: DraftRevision, replacement: DraftRevision) -> None:
    draft_id = original.receipt.draft_id
    with pytest.raises(DraftRevisionNotFound):
        await store.read(_AUTHOR, draft_id, replacement.receipt.revision_id)
    assert (await store.read_draft(_AUTHOR, draft_id)).source == original.source


async def test_unavailable_session_entry_reports_that_no_draft_write_was_attempted(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def unavailable(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        yield fail_before_yield(PersistenceBusyError(_PRIVATE))

    monkeypatch.setattr(draft_database, "session", unavailable)
    with pytest.raises(DraftReadUnavailable, match="no write was attempted") as failure:
        await drafts.create(_AUTHOR, "source")
    assert failure.value.__context__ is None


async def test_append_preflight_failure_reports_that_no_draft_write_was_attempted(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = await drafts.create(_AUTHOR, "original")
    open_session = draft_database.session
    insert = AsyncMock()

    @asynccontextmanager
    async def unreadable(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            monkeypatch.setattr(session, "find_one", AsyncMock(side_effect=PersistenceOperationError(_PRIVATE)))
            monkeypatch.setattr(session, "insert", insert)
            yield session

    monkeypatch.setattr(draft_database, "session", unreadable)
    with pytest.raises(DraftReadUnavailable, match="no write was attempted") as failure:
        await drafts.save_revision(_AUTHOR, original.draft_id, original.revision_id, "replacement")
    assert failure.value.__context__ is None
    insert.assert_not_awaited()


async def test_failed_session_exit_after_stale_check_does_not_claim_a_write_was_attempted(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = await drafts.create(_AUTHOR, "original")
    open_session = draft_database.session

    @asynccontextmanager
    async def failing_exit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        try:
            async with open_session(mode=mode) as session:
                yield session
        finally:
            raise PersistenceOperationError(_PRIVATE)

    monkeypatch.setattr(draft_database, "session", failing_exit)
    with pytest.raises(DraftReadUnavailable, match="no write was attempted"):
        await drafts.save_revision(_AUTHOR, original.draft_id, uuid4(), "replacement")
    assert (await drafts.read_draft(_AUTHOR, original.draft_id)).source == "original"


@pytest.mark.parametrize(
    "errors",
    [(PersistenceOperationError, DraftWriteUnconfirmed), (ValueError, ValueError)],
)
async def test_failed_head_mutation_rolls_back_the_revision_and_only_translates_port_errors(
    draft_store: DatabaseDraftStore, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
    errors: tuple[type[Exception], type[Exception]],
) -> None:
    original = _revision(uuid4(), "original")
    await draft_store.create(_AUTHOR, original)
    replacement = _revision(original.receipt.draft_id, "replacement")
    open_session = draft_database.session
    dependency_error, public_error = errors
    error = dependency_error(_PRIVATE)

    @asynccontextmanager
    async def failed_update(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            monkeypatch.setattr(session, "upsert", AsyncMock(side_effect=error))
            yield session

    monkeypatch.setattr(draft_database, "session", failed_update)
    with pytest.raises(public_error) as failure:
        await draft_store.append(_AUTHOR, original.receipt.revision_id, replacement)
    if public_error is DraftWriteUnconfirmed:
        assert str(failure.value) == "Could not confirm the draft write"
        assert failure.value.__context__ is None
    else:
        assert failure.value is error
    await _assert_rolled_back(draft_store, original, replacement)


async def test_failed_session_exit_can_leave_a_committed_draft_write_unconfirmed(
    drafts: PortableConnectorDrafts, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_session = draft_database.session

    @asynccontextmanager
    async def failing_exit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            yield session
        raise PersistenceOperationError(_PRIVATE)

    monkeypatch.setattr(draft_database, "session", failing_exit)
    with pytest.raises(DraftWriteUnconfirmed, match=r"^Could not confirm the draft write$"):
        await drafts.create(_AUTHOR, "source")
    assert len((await drafts.list_drafts(_AUTHOR, 1, None)).drafts) == 1


async def test_explicit_negative_insert_acknowledgement_stays_unconfirmed(
    draft_store: DatabaseDraftStore,
) -> None:
    draft = _revision(uuid4(), "source")
    await draft_store.create(_AUTHOR, draft)
    with pytest.raises(DraftWriteUnconfirmed, match=r"^Could not confirm the draft write$"):
        await draft_store.create(_AUTHOR, draft)
    assert await draft_store.read(_AUTHOR, draft.receipt.draft_id, draft.receipt.revision_id) == draft


async def test_cancelled_append_rolls_back_the_new_revision(
    draft_store: DatabaseDraftStore, draft_database: Database, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = _revision(uuid4(), "original")
    await draft_store.create(_AUTHOR, original)
    replacement = _revision(original.receipt.draft_id, "replacement")
    open_session = draft_database.session
    reached_update = Event()

    async def blocked_update(*args: object) -> None:
        reached_update.set()
        await Event().wait()

    @asynccontextmanager
    async def cancellable_write(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with open_session(mode=mode) as session:
            monkeypatch.setattr(session, "upsert", blocked_update)
            yield session

    monkeypatch.setattr(draft_database, "session", cancellable_write)
    writing = create_task(draft_store.append(_AUTHOR, original.receipt.revision_id, replacement))
    try:
        await wait_for(reached_update.wait(), timeout=1)
    finally:
        writing.cancel()
        with pytest.raises(CancelledError):
            await writing

    test_task = current_task()
    assert test_task is not None and not test_task.cancelling()
    await _assert_rolled_back(draft_store, original, replacement)
