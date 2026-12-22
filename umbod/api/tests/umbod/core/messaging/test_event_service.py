from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    CallerSnapshot,
    DeclaredIssuer,
    GroupMembership,
    SubjectIdentity,
)
from umbod.core.messaging.event_cursor import CursorCodec
from umbod.core.messaging.event_service import EventRow, EventService, EventStream
from umbod.core.persistence import Database, ReadSession

pytestmark = pytest.mark.asyncio
_CALLER = CallerSnapshot(
    caller=CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(issuer=DeclaredIssuer(value="issuer"), subject="reader"),
    ),
    groups=GroupMembership(group_ids=()),
)
_KEY = "event-service-test-key"


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@dataclass(frozen=True)
class _Stream:
    watermark: int
    after_position: int
    rows: tuple[EventRow[str], ...]

    def binding(self) -> bytes:
        return b"synthetic"

    async def read(self, *, after: int, through: int, limit: int) -> tuple[EventRow[str], ...]:
        assert self.after_position <= after < through <= self.watermark
        return tuple(row for row in self.rows if after < row.sequence <= through)[:limit]

    async def visible(self, value: str) -> bool:
        return value != "hidden"


class _Provider:
    async def open(self, session: ReadSession, caller: CallerSnapshot, request: _Stream) -> EventStream[str]:
        return request


@pytest.mark.parametrize("tail", ["hidden", "expired"])
async def test_new_floor_probes_only_visible_history_beyond_first_batch(database: Database, tail: str) -> None:
    service = EventService(database, _KEY)
    start = await service.poll(_Provider(), _CALLER, _Stream(0, 0, ()), cursor=None)
    now = datetime.now(UTC)
    old = now - timedelta(days=1)
    recent = tuple(EventRow(i, now, str(i)) for i in range(2, 102))
    rows = (EventRow(1, old, "revoked"), *recent, EventRow(102, old, tail), EventRow(103, now, "last"))
    stream = _Stream(103, 1, rows)
    first = await service.poll(_Provider(), _CALLER, stream, cursor=start.cursor, max_age_ms=60000, max_events=1)
    assert first.truncated is (tail == "expired")
    assert first.has_more and first.changes == ("2",)
    replica = EventService(database, _KEY)
    last = await replica.poll(_Provider(), _CALLER, stream, cursor=first.cursor, max_events=100)
    assert not last.truncated and not last.has_more
    assert last.changes == (*(row.value for row in recent[1:]), "last")


async def test_policy_bound_above_head_never_becomes_a_cursor_or_reset(database: Database) -> None:
    service = EventService(database, _KEY)
    start = await service.poll(_Provider(), _CALLER, _Stream(5, 0, ()), max_age_ms=0)
    assert not start.changes and not start.has_more and not start.truncated
    stream = _Stream(7, 10, ())
    quiet = await service.poll(_Provider(), _CALLER, stream, cursor=start.cursor)
    assert not quiet.changes and not quiet.has_more and not quiet.truncated
    assert CursorCodec(_KEY).decode(stream, quiet.cursor).sequence == 7
    regressed = await service.poll(_Provider(), _CALLER, _Stream(6, 10, ()), cursor=quiet.cursor)
    assert regressed.truncated and not regressed.changes and not regressed.has_more
    assert CursorCodec(_KEY).decode(stream, regressed.cursor).sequence == 6


async def test_filtered_page_advances_to_head_with_overflowing_max_age(database: Database) -> None:
    service = EventService(database, _KEY)
    start = await service.poll(_Provider(), _CALLER, _Stream(1, 0, ()), cursor=None)
    stream = _Stream(4, 0, (EventRow(3, datetime.now(UTC), "hidden"),))
    page = await service.poll(_Provider(), _CALLER, stream, cursor=start.cursor, max_age_ms=10**100)
    assert not page.changes and not page.truncated and not page.has_more
    assert CursorCodec(_KEY).decode(stream, page.cursor).sequence == 4


@pytest.mark.parametrize(("age", "limit"), [(False, 1), (-1, 1), (0, True), (0, 0), (0, -1)])
async def test_invalid_options_rejected_on_bootstrap(database: Database, age: int, limit: int) -> None:
    with pytest.raises(ValueError, match="Invalid event"):
        await EventService(database, _KEY).poll(
            _Provider(), _CALLER, _Stream(0, 0, ()), cursor=None, max_age_ms=age, max_events=limit,
        )
