from datetime import datetime
from typing import Annotated, Literal, cast
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.core.persistence import (
    Field as Column,
    IntegerCodec,
    KeyCodec,
    PydanticJsonCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model

from .configuration import ConfigurationVersion, SkillSourceDefinition


class _SetupModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CreateSource(_SetupModel):
    action: Literal["create"]
    source: SkillSourceDefinition


class UpdateSource(_SetupModel):
    action: Literal["update"]
    source_id: UUID
    expected_configuration_version: ConfigurationVersion
    source: SkillSourceDefinition


SourceProposal = Annotated[CreateSource | UpdateSource, Field(discriminator="action")]


class Pending(_SetupModel):
    setup_id: UUID
    status: Literal["waiting_for_user"]
    expires_at: datetime
    proposal: SourceProposal


class Saved(_SetupModel):
    setup_id: UUID
    status: Literal["saved"]
    source_id: UUID
    configuration_version: ConfigurationVersion


class Closed(_SetupModel):
    setup_id: UUID
    status: Literal["cancelled", "expired", "changed"]


SetupStatus = Pending | Saved | Closed


class Decision(_SetupModel):
    actor_digest: str


class SetupRecord(_SetupModel):
    initiator_digest: str
    decision: Decision | Literal["undecided"]
    fingerprint: str
    state: SetupStatus = Field(discriminator="status")


class SetupKey(_SetupModel):
    setup_id: str


class SetupRow(SetupKey):
    idempotency_key: str
    purge_at: int
    record: SetupRecord


_TABLE = TableIdentity("skill_source_setups")
SETUP_ID = Column[SetupRow, str](_TABLE, "setup_id", TextCodec())
IDEMPOTENCY_KEY = Column[SetupRow, str](_TABLE, "idempotency_key", TextCodec())
PURGE_AT = Column[SetupRow, int](_TABLE, "purge_at", IntegerCodec())
_RECORD = Column[SetupRow, SetupRecord](
    _TABLE, "record", PydanticJsonCodec(SetupRecord)
)
SKILL_SOURCE_SETUP_TABLE = Table(
    _TABLE,
    RowCodec(
        SetupRow,
        cast(
            tuple[Column[SetupRow, object], ...],
            (SETUP_ID, IDEMPOTENCY_KEY, PURGE_AT, _RECORD),
        ),
    ),
    KeyCodec(SetupKey, cast(tuple[Column[SetupRow, object], ...], (SETUP_ID,))),
)
