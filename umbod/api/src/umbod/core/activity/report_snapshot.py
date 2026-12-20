import asyncio
from base64 import b64decode, urlsafe_b64encode
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest, digest
from typing import Annotated

from pydantic import Field

from umbod.core.telemetry.analytics import TelemetryAnalyticsReader
from umbod.core.telemetry.reporting import (
    CursorSigner,
    OwnerScope,
    PageScope,
    Position,
    Snapshot,
    SnapshotExpired,
)
from umbod.core.telemetry.reporting.projection import LATEST, ReportProjection
from umbod.core.telemetry.reporting.selection import Instant, ReportingModel


class InvalidContinuation(ValueError):
    pass


class _Version(ReportingModel):
    as_of: Instant
    watermark: Annotated[int, Field(ge=0, le=LATEST)]
    generation: str


@dataclass(frozen=True, slots=True)
class ReportRead:
    snapshot: Snapshot
    projection: ReportProjection
    signer: CursorSigner
    now: datetime

    def page[T](
        self,
        scope: PageScope,
        rows: Iterable[tuple[Position, T]],
        limit: int,
        cursor: str,
    ) -> tuple[tuple[T, ...], str | None]:
        ordered = sorted(rows, key=lambda pair: scope.sort_key(pair[0]))
        if cursor:
            try:
                position = self.signer.verify(scope, cursor, self.now)
            except ValueError:
                raise InvalidContinuation from None
            after = scope.sort_key(position)
            ordered = [pair for pair in ordered if scope.sort_key(pair[0]) > after]
        token = (
            self.signer.sign(scope, ordered[limit - 1][0])
            if len(ordered) > limit
            else None
        )
        return tuple(item for _, item in ordered[:limit]), token


class ReportSnapshots:
    def __init__(
        self,
        reader: TelemetryAnalyticsReader,
        key: bytes,
        clock: Callable[[], datetime],
    ) -> None:
        self._reader = reader
        self._key = key
        self._clock = clock

    def _sign(self, owner: OwnerScope, payload: bytes) -> str:
        signature = digest(
            self._key,
            b"snapshot\0" + owner.model_dump_json().encode() + b"\0" + payload,
            "sha256",
        )
        return urlsafe_b64encode(signature + payload).decode("ascii")

    def _decode(self, owner: OwnerScope, token: str) -> _Version:
        try:
            payload = b64decode(token, altchars=b"-_", validate=True)[32:]
            if compare_digest(self._sign(owner, payload), token):
                return _Version.model_validate_json(payload)
        except ValueError:
            raise InvalidContinuation from None
        raise InvalidContinuation

    async def read(self, owner: OwnerScope, token: str) -> ReportRead:
        now = self._clock()
        if token:
            version = self._decode(owner, token)
            snapshot = Snapshot(id=token, owner=owner, **version.model_dump())
            if snapshot.expired(now):
                raise SnapshotExpired
            projection = await self._reader.projection(owner, snapshot.watermark)
            if projection.generation != snapshot.generation:
                raise SnapshotExpired
        else:
            projection = await self._reader.projection(owner, LATEST)
            version = _Version(
                as_of=now,
                watermark=projection.watermark,
                generation=projection.generation,
            )
            token = self._sign(owner, version.model_dump_json().encode())
            snapshot = Snapshot(id=token, owner=owner, **version.model_dump())
        scoped = await asyncio.to_thread(projection.for_scope, owner)
        return ReportRead(snapshot, scoped, CursorSigner(self._key), now)
