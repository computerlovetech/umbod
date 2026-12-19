from typing import Literal, cast
from uuid import UUID

from pydantic import Field as ModelField, model_validator

from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.targets import TargetRef

from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.proxies import Model

from ..managed.http_inventory import MAX_HTTP_TARGETS
from .models import AttentionReason, ProposedAuthentication


class PendingHttpTarget(ProposedAuthentication):
    target_id: str
    action: Literal["configure", "replace"]
    generation: str


type PendingTarget = PendingHttpTarget


class Pending(Model):
    kind: Literal["pending"]
    targets: tuple[PendingTarget, ...] = ModelField(max_length=MAX_HTTP_TARGETS)
    configuration_generation: str
    configuration: dict[str, str] = ModelField(repr=False)


def version_key(ref: TargetRef) -> str:
    if ref.kind == HTTP_DECLARATIONS.kind:
        return ref.target_id
    return f":{len(ref.kind)}:{ref.kind}:{ref.target_id}"


class Saved(Model):
    kind: Literal["saved"]
    versions: dict[str, UUID]
    configuration_generation: str


class Closed(Model):
    kind: Literal["closed"]
    reason: AttentionReason


class SetupRecord(Model):
    connector_id: UUID
    revision_id: UUID
    fingerprint: str
    expires_at: int
    state: Pending | Saved | Closed = ModelField(discriminator="kind")

    @model_validator(mode="before")
    @classmethod
    def migrate_single_target(cls, value: object) -> object:
        match value:
            case {"target": {"connector_id": connector, "revision_id": revision, "target_id": target}, "state": state, **record}:
                match state:
                    case {"kind": "pending"}:
                        state = {"kind": "closed", "reason": "configuration_changed"}
                    case {"kind": "saved", "version": version}:
                        state = {"kind": "saved", "versions": {target: version}, "configuration_generation": "initial"}
                return {**record, "connector_id": connector, "revision_id": revision, "state": state}
            case _:
                return value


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
