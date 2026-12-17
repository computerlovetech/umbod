from base64 import b64decode, urlsafe_b64encode
from datetime import datetime, timedelta
from enum import StrEnum
from hmac import compare_digest, digest
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from umbod.core.telemetry.genai import UNAVAILABLE
from umbod.core.telemetry.genai.usage import Unavailable

from .selection import (
    Dimension,
    Identifier,
    Instant,
    OwnerScope,
    ReportingModel,
    Selection,
)


class Order(StrEnum):
    ASC = "asc"
    DESC = "desc"


class Operations(ReportingModel):
    resource: Literal["operations"] = "operations"
    order: Order = Order.DESC


class Conversations(ReportingModel):
    resource: Literal["conversations"] = "conversations"
    search: Annotated[str, Field(max_length=128)] = ""

    def matches(self, display_reference: str, harness_name: str) -> bool:
        query = self.search.casefold()
        return query in display_reference.casefold() or query in harness_name.casefold()


class Groups(ReportingModel):
    resource: Literal["summary"] = "summary"
    group_by: Dimension


class Snapshot(ReportingModel):
    id: Identifier
    owner: OwnerScope
    as_of: Instant
    generation: Identifier
    watermark: Annotated[int, Field(ge=0)]

    def expired(self, now: datetime) -> bool:
        return now >= self.as_of + timedelta(minutes=15)


type Limit = Annotated[int, Field(ge=1, le=100)]


class PageRequest(ReportingModel):
    limit: Limit = 20
    cursor: Identifier | Unavailable = UNAVAILABLE


class Page[T](ReportingModel):
    items: tuple[T, ...]
    limit: Limit
    next_cursor: Identifier | Unavailable

    @model_validator(mode="after")
    def validate_size(self) -> Self:
        if len(self.items) > self.limit:
            raise ValueError("Page exceeds limit")
        return self


class PageScope(ReportingModel):
    selection: Selection
    resource: Operations | Conversations | Groups
    snapshot: Snapshot

    @model_validator(mode="after")
    def validate_owner(self) -> Self:
        if self.snapshot.owner != self.selection.owner:
            raise ValueError("Snapshot owner mismatch")
        return self

    def sort_key(self, position: "Position") -> tuple[int, str]:
        match self.resource:
            case Operations(order=Order.ASC) | Groups(group_by=Dimension.DAY):
                return position.sort_value, position.key
            case _:
                return -position.sort_value, position.key


class Position(ReportingModel):
    sort_value: int
    key: Identifier


class CursorSigner:
    def __init__(self, secret: bytes) -> None:
        if len(secret) < 32:
            raise ValueError("Expected at least 32 bytes of signing key material")
        self._secret = secret

    def _encode(self, scope: PageScope, payload: bytes) -> bytes:
        message = scope.model_dump_json().encode() + b"\x00" + payload
        signature = digest(self._secret, message, "sha256")
        return urlsafe_b64encode(signature + payload)

    def sign(self, scope: PageScope, position: Position) -> str:
        return self._encode(scope, position.model_dump_json().encode()).decode("ascii")

    def verify(self, scope: PageScope, cursor: str, now: datetime) -> Position:
        encoded = cursor.encode("ascii")
        payload = b64decode(encoded, altchars=b"-_", validate=True)[32:]
        if not compare_digest(self._encode(scope, payload), encoded):
            raise ValueError("Invalid cursor")
        if scope.snapshot.expired(now):
            raise SnapshotExpired("Snapshot expired")
        return Position.model_validate_json(payload)


class SnapshotExpired(ValueError):
    pass
