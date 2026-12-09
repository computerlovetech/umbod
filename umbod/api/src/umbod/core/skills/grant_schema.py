from typing import cast
from uuid import UUID

from pydantic import ConfigDict, field_validator

from umbod.core.groups.models import GroupInstanceId
from umbod.core.persistence import (
    Field,
    KeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
)
from umbod.proxies import Model

from .models import SkillName


class SkillGroupGrantRow(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    skill_name: SkillName
    group_instance_id: GroupInstanceId

    @field_validator("source_id")
    @classmethod
    def validate_source_id(cls, source_id: str) -> str:
        if str(UUID(source_id)) != source_id:
            raise ValueError("Skill grant sources require canonical UUID text")
        return source_id


_IDENTITY = TableIdentity("skill_group_grants")
GRANT_SOURCE_ID = Field[SkillGroupGrantRow, str](_IDENTITY, "source_id", TextCodec())
GRANT_SKILL_NAME = Field[SkillGroupGrantRow, str](_IDENTITY, "skill_name", TextCodec())
GRANT_GROUP_INSTANCE_ID = Field[SkillGroupGrantRow, str](
    _IDENTITY, "group_instance_id", TextCodec()
)
_KEY_FIELDS = (
    cast(Field[SkillGroupGrantRow, object], GRANT_SOURCE_ID),
    cast(Field[SkillGroupGrantRow, object], GRANT_SKILL_NAME),
    cast(Field[SkillGroupGrantRow, object], GRANT_GROUP_INSTANCE_ID),
)
SKILL_GROUP_GRANT_TABLE = Table(
    _IDENTITY,
    RowCodec(SkillGroupGrantRow, _KEY_FIELDS),
    KeyCodec(SkillGroupGrantRow, _KEY_FIELDS),
)
