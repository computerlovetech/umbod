from base64 import b64decode, b64encode
from typing import Annotated, ClassVar, TypeVar, cast

from pydantic import (
    BeforeValidator,
    NonNegativeInt,
    PlainSerializer,
    PositiveInt,
    StrictBytes,
)

from umbod.core.persistence import (
    ColumnType,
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

from .configuration import ConfigurationVersion
from .sources import NonblankText, SkillSourceSnapshot


def _decode_content(value: object) -> object:
    if isinstance(value, str):
        return b64decode(value, validate=True)
    return value


def _encode_content(value: bytes) -> str:
    return b64encode(value).decode("ascii")


_StoredContent = Annotated[
    StrictBytes,
    BeforeValidator(_decode_content),
    PlainSerializer(_encode_content, when_used="json"),
]


class _StoredFile(Model):
    path: str
    content: _StoredContent


class _StoredSkill(Model):
    name: str
    description: str
    skill_md: _StoredContent
    files: tuple[_StoredFile, ...]


class _StoredSnapshot(Model):
    commit_id: str
    skills: tuple[_StoredSkill, ...]


class _SnapshotCodec:
    column_type: ClassVar[ColumnType] = ColumnType.JSON
    _codec = PydanticJsonCodec(_StoredSnapshot)

    def encode(self, value: SkillSourceSnapshot) -> object:
        return self._codec.encode(_StoredSnapshot.model_validate(value.model_dump()))

    def decode(self, value: object) -> SkillSourceSnapshot:
        return SkillSourceSnapshot.model_validate(
            self._codec.decode(value).model_dump()
        )


class SkillSnapshotKey(Model):
    source_id: NonblankText


class _SnapshotRow(SkillSnapshotKey):
    configuration_version: ConfigurationVersion
    publication_version: NonNegativeInt
    snapshot: SkillSourceSnapshot


class PendingSkillSnapshotRow(_SnapshotRow):
    candidate_id: NonblankText


class PublishedSkillSnapshotRow(_SnapshotRow):
    publication_version: PositiveInt


_RowT = TypeVar("_RowT", bound=_SnapshotRow)


def _table(
    row_type: type[_RowT],
    key: Field[_RowT, str],
    publication_version: Field[_RowT, int],
    *additional_fields: Field[_RowT, object],
) -> Table[_RowT, SkillSnapshotKey]:
    identity = key.table_identity
    return Table(
        identity,
        RowCodec(
            row_type,
            (
                cast(Field[_RowT, object], key),
                Field(identity, "configuration_version", IntegerCodec()),
                cast(Field[_RowT, object], publication_version),
                Field(identity, "snapshot", _SnapshotCodec()),
                *additional_fields,
            ),
        ),
        KeyCodec(SkillSnapshotKey, (cast(Field[_RowT, object], key),)),
    )


_PENDING = TableIdentity("skill_pending_snapshots")
PENDING_SKILL_SOURCE_ID = Field[PendingSkillSnapshotRow, str](
    _PENDING, "source_id", TextCodec()
)
PENDING_SKILL_CANDIDATE_ID = Field[PendingSkillSnapshotRow, str](
    _PENDING, "candidate_id", TextCodec()
)
PENDING_SKILL_SNAPSHOT_TABLE = _table(
    PendingSkillSnapshotRow,
    PENDING_SKILL_SOURCE_ID,
    Field(_PENDING, "publication_version", IntegerCodec()),
    cast(Field[PendingSkillSnapshotRow, object], PENDING_SKILL_CANDIDATE_ID),
)
_PUBLISHED = TableIdentity("skill_published_snapshots")
PUBLISHED_SKILL_SOURCE_ID = Field[PublishedSkillSnapshotRow, str](
    _PUBLISHED, "source_id", TextCodec()
)
SKILL_PUBLICATION_VERSION = Field[PublishedSkillSnapshotRow, int](
    _PUBLISHED, "publication_version", IntegerCodec()
)
PUBLISHED_SKILL_SNAPSHOT_TABLE = _table(
    PublishedSkillSnapshotRow, PUBLISHED_SKILL_SOURCE_ID, SKILL_PUBLICATION_VERSION
)
