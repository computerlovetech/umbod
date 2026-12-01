from typing import cast

from pydantic import Field as ModelField

from umbod.proxies import Model, PydanticModel
from umbod.core.persistence import Field, Fields, KeyCodec, RowCodec, Table, TableIdentity, TextCodec

from .models import DraftValidationStatus


class DraftKey(Model):
    draft_id: str


class DraftRow(DraftKey):
    issuer: str = ModelField(repr=False)
    subject: str = ModelField(repr=False)
    head_revision_id: str


class RevisionKey(Model):
    draft_id: str
    revision_id: str


class RevisionRow(RevisionKey):
    source: str = ModelField(repr=False)
    source_sha256: str


class RevisionDigest(Model):
    source_sha256: str


class KeyedRevisionDigest(RevisionKey):
    source_sha256: str


class RevisionActorRow(RevisionKey):
    issuer: str = ModelField(repr=False)
    subject: str = ModelField(repr=False)


class ValidationRow(RevisionKey):
    status: DraftValidationStatus
    profile_id: str
    issuer: str = ModelField(repr=False)
    subject: str = ModelField(repr=False)


_DRAFT = TableIdentity("portable_connector_drafts")
DRAFT_ID = Field[DraftRow, str](_DRAFT, "draft_id", TextCodec())
AUTHOR_ISSUER = Field[DraftRow, str](_DRAFT, "issuer", TextCodec())
AUTHOR_SUBJECT = Field[DraftRow, str](_DRAFT, "subject", TextCodec())
_HEAD = Field[DraftRow, str](_DRAFT, "head_revision_id", TextCodec())
DRAFT_TABLE = Table(
    _DRAFT,
    RowCodec(DraftRow, cast(tuple[Field[DraftRow, object], ...], (DRAFT_ID, AUTHOR_ISSUER, AUTHOR_SUBJECT, _HEAD))),
    KeyCodec(DraftKey, cast(tuple[Field[DraftRow, object], ...], (DRAFT_ID,))),
)

DRAFT_KEY_PROJECTION = Fields(DraftKey, (cast(Field[DraftRow, object], DRAFT_ID),))

_REVISION = TableIdentity("portable_connector_revisions")
REVISION_DRAFT_ID = Field[RevisionRow, str](_REVISION, "draft_id", TextCodec())
REVISION_ID = Field[RevisionRow, str](_REVISION, "revision_id", TextCodec())
_SOURCE = Field[RevisionRow, str](_REVISION, "source", TextCodec())
_HASH = Field[RevisionRow, str](_REVISION, "source_sha256", TextCodec())
REVISION_TABLE = Table(
    _REVISION,
    RowCodec(RevisionRow, cast(tuple[Field[RevisionRow, object], ...], (REVISION_DRAFT_ID, REVISION_ID, _SOURCE, _HASH))),
    KeyCodec(RevisionKey, cast(tuple[Field[RevisionRow, object], ...], (REVISION_DRAFT_ID, REVISION_ID))),
)

REVISION_DIGEST = Fields(RevisionDigest, (cast(Field[RevisionRow, object], _HASH),))
REVISION_KEYED_DIGEST = Fields(
    KeyedRevisionDigest,
    cast(tuple[Field[RevisionRow, object], ...], (REVISION_DRAFT_ID, REVISION_ID, _HASH)),
)

_SHARED = TableIdentity("portable_connector_shared_drafts")
SHARED_DRAFT_ID = Field[DraftKey, str](_SHARED, "draft_id", TextCodec())
_SHARED_FIELDS = (cast(Field[DraftKey, object], SHARED_DRAFT_ID),)
SHARED_DRAFT_TABLE = Table(_SHARED, RowCodec(DraftKey, _SHARED_FIELDS), KeyCodec(DraftKey, _SHARED_FIELDS))

_ACTOR = TableIdentity("portable_connector_revision_actors")
ACTOR_DRAFT_ID = Field[RevisionActorRow, str](_ACTOR, "draft_id", TextCodec())
ACTOR_REVISION_ID = Field[RevisionActorRow, str](_ACTOR, "revision_id", TextCodec())
_ACTOR_ISSUER = Field[RevisionActorRow, str](_ACTOR, "issuer", TextCodec())
_ACTOR_SUBJECT = Field[RevisionActorRow, str](_ACTOR, "subject", TextCodec())
_ACTOR_KEY_FIELDS = cast(tuple[Field[RevisionActorRow, object], ...], (ACTOR_DRAFT_ID, ACTOR_REVISION_ID))
REVISION_ACTOR_TABLE = Table(
    _ACTOR,
    RowCodec(RevisionActorRow, _ACTOR_KEY_FIELDS + cast(tuple[Field[RevisionActorRow, object], ...], (_ACTOR_ISSUER, _ACTOR_SUBJECT))),
    KeyCodec(RevisionKey, _ACTOR_KEY_FIELDS),
)

_VALIDATION = TableIdentity("portable_connector_revision_validations")
VALIDATION_DRAFT_ID = Field[ValidationRow, str](_VALIDATION, "draft_id", TextCodec())
VALIDATION_REVISION_ID = Field[ValidationRow, str](_VALIDATION, "revision_id", TextCodec())
_STATUS = Field[ValidationRow, str](_VALIDATION, "status", TextCodec())
_PROFILE_ID = Field[ValidationRow, str](_VALIDATION, "profile_id", TextCodec())
_VALIDATOR_ISSUER = Field[ValidationRow, str](_VALIDATION, "issuer", TextCodec())
_VALIDATOR_SUBJECT = Field[ValidationRow, str](_VALIDATION, "subject", TextCodec())
_VALIDATION_KEY_FIELDS = cast(tuple[Field[ValidationRow, object], ...], (VALIDATION_DRAFT_ID, VALIDATION_REVISION_ID))
_VALIDATION_FIELDS = cast(tuple[Field[ValidationRow, object], ...], (_STATUS, _PROFILE_ID, _VALIDATOR_ISSUER, _VALIDATOR_SUBJECT))
REVISION_VALIDATION_TABLE = Table(
    _VALIDATION,
    RowCodec(ValidationRow, _VALIDATION_KEY_FIELDS + _VALIDATION_FIELDS),
    KeyCodec(RevisionKey, _VALIDATION_KEY_FIELDS),
)

PORTABLE_CONNECTOR_DRAFT_TABLES = cast(
    tuple[Table[PydanticModel, PydanticModel], ...],
    (DRAFT_TABLE, REVISION_TABLE, SHARED_DRAFT_TABLE, REVISION_ACTOR_TABLE, REVISION_VALIDATION_TABLE),
)
