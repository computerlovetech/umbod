from typing import cast

from pydantic import RootModel

from umbod.core.persistence import (
    Field,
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


class SkillSourceKey(Model):
    id: str


class StoredSkillSourceDefinition(RootModel[SkillSourceDefinition]):
    pass


class SkillSourceRow(SkillSourceKey):
    configuration_version: ConfigurationVersion
    definition: StoredSkillSourceDefinition


_IDENTITY = TableIdentity("skill_sources")
SKILL_SOURCE_ID = Field[SkillSourceRow, str](_IDENTITY, "id", TextCodec())
_VERSION = Field[SkillSourceRow, int](
    _IDENTITY, "configuration_version", IntegerCodec()
)
SKILL_SOURCE_DEFINITION = Field[SkillSourceRow, StoredSkillSourceDefinition](
    _IDENTITY, "definition", PydanticJsonCodec(StoredSkillSourceDefinition)
)
SKILL_SOURCE_TABLE = Table(
    _IDENTITY,
    RowCodec(
        SkillSourceRow,
        cast(
            tuple[Field[SkillSourceRow, object], ...],
            (SKILL_SOURCE_ID, _VERSION, SKILL_SOURCE_DEFINITION),
        ),
    ),
    KeyCodec(
        SkillSourceKey,
        cast(tuple[Field[SkillSourceRow, object], ...], (SKILL_SOURCE_ID,)),
    ),
)
