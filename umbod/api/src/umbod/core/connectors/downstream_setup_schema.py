from typing import Literal, cast

from pydantic import Field as ModelField, model_validator

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.models import PublicPath, default_public_path, default_tool_name_prefix
from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.proxies import Model


class Proposal(Model):
    kind: Literal["pending"]
    endpoint_url: str
    display_name: str
    capability_description: CapabilityDescription
    tool_name_prefix: ToolNamePrefix = ModelField(max_length=128)
    public_path: PublicPath

    @model_validator(mode="before")
    @classmethod
    def restore_endpoint_only_review(cls, value: object) -> object:
        if not isinstance(value, dict) or set(value) != {"kind", "endpoint_url", "display_name"}:
            return value
        name = str(value["display_name"])
        return {
            **value,
            "capability_description": f"{name} connector capabilities",
            "tool_name_prefix": default_tool_name_prefix(name),
            "public_path": default_public_path(name),
        }


class Registration(Model):
    kind: Literal["registered"]
    connector_id: str
    authorization_mode: Literal["personal", "shared"]


class Closed(Model):
    kind: Literal["closed"]
    reason: Literal["expired", "cancelled", "deleted"]


class ReviewRecord(Model):
    fingerprint: str
    expires_at: int
    state: Proposal | Registration | Closed = ModelField(discriminator="kind")


class ReviewKey(Model):
    setup_id: str


class ReviewRow(ReviewKey):
    idempotency_key: str
    purge_at: int
    record: ReviewRecord


_TABLE = TableIdentity("downstream_mcp_setups")
SETUP_ID = Field[ReviewRow, str](_TABLE, "setup_id", TextCodec())
IDEMPOTENCY_KEY = Field[ReviewRow, str](_TABLE, "idempotency_key", TextCodec())
PURGE_AT = Field[ReviewRow, int](_TABLE, "purge_at", IntegerCodec())
_RECORD = Field[ReviewRow, ReviewRecord](_TABLE, "record", PydanticJsonCodec(ReviewRecord))
SETUPS = Table(
    _TABLE,
    RowCodec(ReviewRow, cast(tuple[Field[ReviewRow, object], ...], (SETUP_ID, IDEMPOTENCY_KEY, PURGE_AT, _RECORD))),
    KeyCodec(ReviewKey, cast(tuple[Field[ReviewRow, object], ...], (SETUP_ID,))),
)
