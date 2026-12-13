from typing import Literal, cast
from uuid import UUID

from pydantic import Field as ModelField

from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.proxies import Model

from ..managed.http_authentication import PortableHttpAuthenticationMetadata
from ..managed.schema import ManagedHttpTargetKey
from .models import AttentionReason


class Pending(Model):
    kind: Literal["pending"]
    generation: str
    proposal: PortableHttpAuthenticationMetadata
    configuration: dict[str, str] = ModelField(default_factory=dict, repr=False)


class Saved(Model):
    kind: Literal["saved"]
    version: UUID


class Closed(Model):
    kind: Literal["closed"]
    reason: AttentionReason


class SetupRecord(Model):
    target: ManagedHttpTargetKey
    fingerprint: str
    expires_at: int
    state: Pending | Saved | Closed = ModelField(discriminator="kind")


class SetupKey(Model):
    setup_id: str


class SetupRow(SetupKey):
    idempotency_key: str
    purge_at: int
    record: SetupRecord


_TABLE = TableIdentity("portable_http_setups")
SETUP_ID = Field[SetupRow, str](_TABLE, "setup_id", TextCodec())
IDEMPOTENCY_KEY = Field[SetupRow, str](_TABLE, "idempotency_key", TextCodec())
PURGE_AT = Field[SetupRow, int](_TABLE, "purge_at", IntegerCodec())
_RECORD = Field[SetupRow, SetupRecord](_TABLE, "record", PydanticJsonCodec(SetupRecord))
SETUPS = Table(
    _TABLE,
    RowCodec(SetupRow, cast(tuple[Field[SetupRow, object], ...], (SETUP_ID, IDEMPOTENCY_KEY, PURGE_AT, _RECORD))),
    KeyCodec(SetupKey, cast(tuple[Field[SetupRow, object], ...], (SETUP_ID,))),
)
