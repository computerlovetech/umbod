from typing import Literal, cast

from pydantic import Field as ModelField

from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.proxies import Model


class Pending(Model):
    kind: Literal["pending"]
    settings: dict[str, str] = ModelField(repr=False)


class Saved(Model):
    kind: Literal["saved"]


class Closed(Model):
    kind: Literal["closed"]
    reason: Literal["cancelled", "expired", "configuration_changed", "connector_unavailable"]


class SetupRecord(Model):
    connector_id: str
    revision: str
    fingerprint: str
    expires_at: int
    state: Pending | Saved | Closed = ModelField(discriminator="kind")


class SetupKey(Model):
    setup_id: str


class SetupRow(SetupKey):
    idempotency_key: str
    purge_at: int
    record: SetupRecord


_TABLE = TableIdentity("native_connector_setups")
SETUP_ID = Field[SetupRow, str](_TABLE, "setup_id", TextCodec())
IDEMPOTENCY_KEY = Field[SetupRow, str](_TABLE, "idempotency_key", TextCodec())
PURGE_AT = Field[SetupRow, int](_TABLE, "purge_at", IntegerCodec())
_RECORD = Field[SetupRow, SetupRecord](_TABLE, "record", PydanticJsonCodec(SetupRecord))
SETUPS = Table(
    _TABLE,
    RowCodec(SetupRow, cast(tuple[Field[SetupRow, object], ...], (SETUP_ID, IDEMPOTENCY_KEY, PURGE_AT, _RECORD))),
    KeyCodec(SetupKey, cast(tuple[Field[SetupRow, object], ...], (SETUP_ID,))),
)
