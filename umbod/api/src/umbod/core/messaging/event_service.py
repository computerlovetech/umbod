from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NotRequired, Protocol, TypedDict, Unpack

from umbod.core.callers import CallerSnapshot
from umbod.core.persistence import Database, ReadSession

from .event_cursor import CursorBinding, CursorCodec, Position

__all__ = ["EventAccessDenied", "EventPage", "EventProvider", "EventRow", "EventService", "EventStream", "ReplayOptions"]

_BEGINNING = datetime.min.replace(tzinfo=UTC)
_MAX_EVENTS = 100


class ReplayOptions(TypedDict):
    cursor: NotRequired[str | None]
    max_age_ms: NotRequired[int | None]
    max_events: NotRequired[int | None]


class EventAccessDenied(Exception):
    pass


@dataclass(frozen=True)
class EventRow[T]:
    sequence: int
    occurred_at: datetime
    value: T


@dataclass(frozen=True)
class EventPage[T]:
    changes: tuple[T, ...]
    cursor: str
    truncated: bool
    has_more: bool


class EventStream[T](CursorBinding, Protocol):
    @property
    def watermark(self) -> int: ...

    @property
    def after_position(self) -> int: ...

    async def read(self, *, after: int, through: int, limit: int) -> tuple[EventRow[T], ...]: ...

    async def visible(self, value: T) -> bool: ...


class EventProvider[Q, T](Protocol):
    async def open(self, session: ReadSession, caller: CallerSnapshot, request: Q) -> EventStream[T]: ...


async def _rows[T](stream: EventStream[T], saved: Position) -> AsyncIterator[EventRow[T]]:
    after = max(saved.sequence, stream.after_position)
    while after < stream.watermark:
        batch = await stream.read(after=after, through=stream.watermark, limit=_MAX_EVENTS)
        for row in batch:
            yield row
        if len(batch) < _MAX_EVENTS:
            break
        after = batch[-1].sequence


async def _collect[T](
    stream: EventStream[T], saved: Position, floor: datetime, limit: int,
) -> tuple[list[EventRow[T]], bool]:
    truncated = floor > saved.anchor
    visible: list[EventRow[T]] = []
    async for row in _rows(stream, saved):
        if row.occurred_at < floor:
            if not truncated and row.occurred_at >= saved.floor:
                truncated = await stream.visible(row.value)
        elif len(visible) <= limit and await stream.visible(row.value):
            visible.append(row)
        if len(visible) > limit and (truncated or floor == saved.floor):
            break
    return visible, truncated


def _replay_limits(now: datetime, options: ReplayOptions) -> tuple[datetime, int]:
    max_age_ms = options.get("max_age_ms")
    max_events = options.get("max_events")
    if max_events is not None and (type(max_events) is not int or max_events < 1):
        raise ValueError("Invalid event limit")
    if max_age_ms is not None and (type(max_age_ms) is not int or max_age_ms < 0):
        raise ValueError("Invalid event age")
    floor = _BEGINNING
    if max_age_ms is not None and max_age_ms <= (now - _BEGINNING) // timedelta(milliseconds=1):
        floor = now - timedelta(milliseconds=max_age_ms)
    return floor, min(max_events or 50, _MAX_EVENTS)


class EventService:
    def __init__(self, database: Database, cursor_key: str) -> None:
        self._database = database
        self._codec = CursorCodec(cursor_key)

    async def poll[Q, T](
        self, provider: EventProvider[Q, T], caller: CallerSnapshot, request: Q, **options: Unpack[ReplayOptions],
    ) -> EventPage[T]:
        now = datetime.now(UTC)
        cursor = options.get("cursor")
        age_floor, limit = _replay_limits(now, options)
        async with self._database.read_session() as session:
            stream = await provider.open(session, caller, request)
            head = Position(stream.watermark, now, _BEGINNING)
            if cursor is None:
                return EventPage((), self._codec.encode(stream, head), False, False)
            saved = self._codec.decode(stream, cursor)
            if saved.sequence > stream.watermark:
                return EventPage((), self._codec.encode(stream, head), True, False)
            floor = max(saved.floor, age_floor)
            rows, truncated = await _collect(stream, saved, floor, limit)
            has_more = len(rows) > limit
            if has_more:
                rows.pop()
                head = Position(rows[-1].sequence, rows[-1].occurred_at, floor)
            changes = tuple(row.value for row in rows)
            return EventPage(changes, self._codec.encode(stream, head), truncated, has_more)
