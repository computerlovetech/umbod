from operator import not_
from typing import Annotated, Self, cast
from uuid import UUID

from pydantic import BeforeValidator, ConfigDict, Field as ModelField, RootModel
from umbod_sdk.connectors.api.http_headers import validate_token_header_name, validate_token_slot
from umbod_sdk.connectors.api.http_operations import MAX_TOKEN_SLOTS

from umbod.proxies import Model
from umbod.core.persistence import BooleanCodec, Field, Fields, JsonValueCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec

from ..draft_validation.models import PortableToolDescription


class ManagedConnectorKey(Model):
    draft_id: str = ModelField(repr=False)


class ManagedPinRow(ManagedConnectorKey):
    connector_id: str
    revision_id: str = ModelField(repr=False)
    source_sha256: str = ModelField(repr=False)
    profile_id: str
    display_name: str


class ManagedConnectorRow(ManagedPinRow):
    status: str
    declared_connector_id: str
    description: str
    configuration_schema_json: str = ModelField(repr=False)


_MANAGED = TableIdentity("portable_managed_connectors")
DRAFT_ID = Field[ManagedConnectorRow, str](_MANAGED, "draft_id", TextCodec())
CONNECTOR_ID = Field[ManagedConnectorRow, str](_MANAGED, "connector_id", TextCodec())
_REVISION_ID = Field[ManagedConnectorRow, str](_MANAGED, "revision_id", TextCodec())
_SOURCE_SHA = Field[ManagedConnectorRow, str](_MANAGED, "source_sha256", TextCodec())
_PROFILE_ID = Field[ManagedConnectorRow, str](_MANAGED, "profile_id", TextCodec())
_STATUS = Field[ManagedConnectorRow, str](_MANAGED, "status", TextCodec())
_DECLARED_ID = Field[ManagedConnectorRow, str](_MANAGED, "declared_connector_id", TextCodec())
_NAME = Field[ManagedConnectorRow, str](_MANAGED, "display_name", TextCodec())
_DESCRIPTION = Field[ManagedConnectorRow, str](_MANAGED, "description", TextCodec())
_CONFIGURATION_SCHEMA = Field[ManagedConnectorRow, str](_MANAGED, "configuration_schema_json", TextCodec())
MANAGED_CONNECTOR_TABLE = Table(
    _MANAGED,
    RowCodec(ManagedConnectorRow, cast(tuple[Field[ManagedConnectorRow, object], ...], (
        DRAFT_ID, CONNECTOR_ID, _REVISION_ID, _SOURCE_SHA, _PROFILE_ID, _STATUS, _DECLARED_ID, _NAME,
        _DESCRIPTION, _CONFIGURATION_SCHEMA,
    ))),
    KeyCodec(ManagedConnectorKey, cast(tuple[Field[ManagedConnectorRow, object], ...], (DRAFT_ID,))),
)


MANAGED_PIN_PROJECTION = Fields(
    ManagedPinRow,
    cast(tuple[Field[ManagedConnectorRow, object], ...], (DRAFT_ID, CONNECTOR_ID, _REVISION_ID, _SOURCE_SHA, _PROFILE_ID, _NAME)),
)


class ManagedSubmissionActorRow(ManagedConnectorKey):
    issuer: str = ModelField(repr=False)
    subject: str = ModelField(repr=False)


_SUBMISSION_ACTORS = TableIdentity("portable_managed_submission_actors")
SUBMISSION_ACTOR_DRAFT_ID = Field[ManagedSubmissionActorRow, str](_SUBMISSION_ACTORS, "draft_id", TextCodec())
_ACTOR_ISSUER = Field[ManagedSubmissionActorRow, str](_SUBMISSION_ACTORS, "issuer", TextCodec())
_ACTOR_SUBJECT = Field[ManagedSubmissionActorRow, str](_SUBMISSION_ACTORS, "subject", TextCodec())
_SUBMISSION_ACTOR_KEY_FIELDS = cast(tuple[Field[ManagedSubmissionActorRow, object], ...], (SUBMISSION_ACTOR_DRAFT_ID,))
MANAGED_SUBMISSION_ACTOR_TABLE = Table(
    _SUBMISSION_ACTORS,
    RowCodec(ManagedSubmissionActorRow, (*_SUBMISSION_ACTOR_KEY_FIELDS, _ACTOR_ISSUER, _ACTOR_SUBJECT)),
    KeyCodec(ManagedConnectorKey, _SUBMISSION_ACTOR_KEY_FIELDS),
)


class ManagedCapabilityDescriptionKey(Model):
    connector_id: str


class ManagedCapabilityDescriptionRow(ManagedCapabilityDescriptionKey):
    description: str


_CAPABILITY_DESCRIPTIONS = TableIdentity("portable_managed_capability_descriptions")
CAPABILITY_DESCRIPTION_CONNECTOR_ID = Field[ManagedCapabilityDescriptionRow, str](
    _CAPABILITY_DESCRIPTIONS, "connector_id", TextCodec(),
)
_CAPABILITY_DESCRIPTION = Field[ManagedCapabilityDescriptionRow, str](
    _CAPABILITY_DESCRIPTIONS, "description", TextCodec(),
)
_MANAGED_CAPABILITY_DESCRIPTION_KEY_FIELDS = cast(
    tuple[Field[ManagedCapabilityDescriptionRow, object], ...],
    (CAPABILITY_DESCRIPTION_CONNECTOR_ID,),
)
MANAGED_CAPABILITY_DESCRIPTION_TABLE = Table(
    _CAPABILITY_DESCRIPTIONS,
    RowCodec(ManagedCapabilityDescriptionRow, (*_MANAGED_CAPABILITY_DESCRIPTION_KEY_FIELDS, _CAPABILITY_DESCRIPTION)),
    KeyCodec(ManagedCapabilityDescriptionKey, _MANAGED_CAPABILITY_DESCRIPTION_KEY_FIELDS),
)


class ManagedCatalogRow(Model):
    connector_id: str
    status: str
    display_name: str
    description: str


class ManagedCatalogDraftRow(ManagedCatalogRow):
    draft_id: str = ModelField(repr=False)


class ManagedCatalogDetailRow(ManagedCatalogRow):
    revision_id: str = ModelField(repr=False)
    configuration_schema_json: str = ModelField(repr=False)


_CATALOG_FIELDS = cast(tuple[Field[ManagedConnectorRow, object], ...], (CONNECTOR_ID, _STATUS, _NAME, _DESCRIPTION))
MANAGED_CATALOG_PROJECTION = Fields(ManagedCatalogRow, _CATALOG_FIELDS)
MANAGED_CATALOG_DRAFT_PROJECTION = Fields(
    ManagedCatalogDraftRow, (*_CATALOG_FIELDS, cast(Field[ManagedConnectorRow, object], DRAFT_ID)),
)
MANAGED_CATALOG_DETAIL_PROJECTION = Fields(
    ManagedCatalogDetailRow, (*_CATALOG_FIELDS, cast(Field[ManagedConnectorRow, object], _REVISION_ID),
                              cast(Field[ManagedConnectorRow, object], _CONFIGURATION_SCHEMA)),
)


def _normalize_header_slots(value: object) -> object:
    headers = {"default": value} if isinstance(value, str) else value
    if not isinstance(headers, dict) or not 1 <= len(headers) <= MAX_TOKEN_SLOTS:
        raise ValueError("Invalid stored token mapping")
    names: set[str] = set()
    for slot, name in headers.items():
        validate_token_slot(slot)
        validate_token_header_name(name)
        if name.lower() in names:
            raise ValueError("Duplicate stored token header")
        names.add(name.lower())
    return headers


class ManagedToolDescriptions(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    tools: list[PortableToolDescription]
    token_headers: dict[str, Annotated[dict[str, str], BeforeValidator(_normalize_header_slots)]] = ModelField(
        default_factory=dict, exclude_if=not_,
    )
    http_operations_sha256: str = ModelField(default="", pattern=r"^(?:[0-9a-f]{64})?$", exclude_if=not_)


class ManagedToolCatalogKey(Model):
    connector_id: str


class ManagedToolCatalogRow(ManagedToolCatalogKey):
    tool_keys: object

    @classmethod
    def from_descriptions(cls, connector_id: str, descriptions: ManagedToolDescriptions) -> Self:
        return cls(connector_id=connector_id, tool_keys=descriptions.model_dump(mode="json"))


_TOOL_CATALOG = TableIdentity("portable_managed_tool_catalogs")
MANAGED_TOOL_CATALOG_CONNECTOR_ID = Field[ManagedToolCatalogRow, str](_TOOL_CATALOG, "connector_id", TextCodec())
_TOOL_KEYS = Field(_TOOL_CATALOG, "tool_keys", JsonValueCodec[object]())
_TOOL_CATALOG_KEY_FIELDS = cast(tuple[Field[ManagedToolCatalogRow, object], ...], (MANAGED_TOOL_CATALOG_CONNECTOR_ID,))
MANAGED_TOOL_CATALOG_TABLE = Table(
    _TOOL_CATALOG,
    RowCodec(ManagedToolCatalogRow, (*_TOOL_CATALOG_KEY_FIELDS, _TOOL_KEYS)),
    KeyCodec(ManagedToolCatalogKey, _TOOL_CATALOG_KEY_FIELDS),
)


class ManagedConfigurationKey(Model):
    connector_id: str


class ManagedValues(RootModel[dict[str, str]]):
    model_config = ConfigDict(strict=True)


class ManagedConfigurationRow(ManagedConfigurationKey):
    configuration: ManagedValues = ModelField(repr=False)


_CONFIGURATIONS = TableIdentity("portable_managed_configurations")
CONFIGURATION_CONNECTOR_ID = Field[ManagedConfigurationRow, str](_CONFIGURATIONS, "connector_id", TextCodec())
_CONFIGURATION = Field(_CONFIGURATIONS, "configuration", PydanticJsonCodec(ManagedValues))
_CONFIGURATION_KEY_FIELDS = cast(tuple[Field[ManagedConfigurationRow, object], ...], (CONFIGURATION_CONNECTOR_ID,))
MANAGED_CONFIGURATION_TABLE = Table(
    _CONFIGURATIONS,
    RowCodec(ManagedConfigurationRow, (*_CONFIGURATION_KEY_FIELDS, _CONFIGURATION)),
    KeyCodec(ManagedConfigurationKey, _CONFIGURATION_KEY_FIELDS),
)
MANAGED_CONFIGURATION_KEY_PROJECTION = Fields(ManagedConfigurationKey, _CONFIGURATION_KEY_FIELDS)


class ConfigurationGeneration(ManagedConfigurationKey):
    generation: str


_CONFIGURATION_GENERATIONS = TableIdentity("portable_configuration_generations")
CONFIGURATION_GENERATION_CONNECTOR = Field[ConfigurationGeneration, str](_CONFIGURATION_GENERATIONS, "connector_id", TextCodec())
_CONFIGURATION_GENERATION = Field[ConfigurationGeneration, str](_CONFIGURATION_GENERATIONS, "generation", TextCodec())
_CONFIGURATION_GENERATION_KEY = cast(tuple[Field[ConfigurationGeneration, object], ...], (CONFIGURATION_GENERATION_CONNECTOR,))
CONFIGURATION_GENERATIONS = Table(
    _CONFIGURATION_GENERATIONS,
    RowCodec(ConfigurationGeneration, (*_CONFIGURATION_GENERATION_KEY, _CONFIGURATION_GENERATION)),
    KeyCodec(ManagedConfigurationKey, _CONFIGURATION_GENERATION_KEY),
)


class ManagedReadinessKey(Model):
    connector_id: str


class ManagedReadinessRow(ManagedReadinessKey):
    generation: str
    ready: bool


_READINESS = TableIdentity("portable_managed_readiness")
READINESS_CONNECTOR_ID = Field[ManagedReadinessRow, str](_READINESS, "connector_id", TextCodec())
READINESS_READY = Field[ManagedReadinessRow, bool](_READINESS, "ready", BooleanCodec())
_READINESS_GENERATION = Field[ManagedReadinessRow, str](_READINESS, "generation", TextCodec())
_READINESS_KEY_FIELDS = cast(tuple[Field[ManagedReadinessRow, object], ...], (READINESS_CONNECTOR_ID,))
MANAGED_READINESS_TABLE = Table(
    _READINESS,
    RowCodec(ManagedReadinessRow, (*_READINESS_KEY_FIELDS, _READINESS_GENERATION, READINESS_READY)),
    KeyCodec(ManagedReadinessKey, _READINESS_KEY_FIELDS),
)
MANAGED_READINESS_KEY_PROJECTION = Fields(ManagedReadinessKey, _READINESS_KEY_FIELDS)


class ManagedConfigurationRejectionRow(ManagedReadinessKey):
    generation: str


_CONFIGURATION_REJECTIONS = TableIdentity("portable_managed_configuration_rejections")
CONFIGURATION_REJECTION_CONNECTOR_ID = Field[ManagedConfigurationRejectionRow, str](_CONFIGURATION_REJECTIONS, "connector_id", TextCodec())
_CONFIGURATION_REJECTION_GENERATION = Field[ManagedConfigurationRejectionRow, str](_CONFIGURATION_REJECTIONS, "generation", TextCodec())
_CONFIGURATION_REJECTION_KEY_FIELDS = cast(tuple[Field[ManagedConfigurationRejectionRow, object], ...], (CONFIGURATION_REJECTION_CONNECTOR_ID,))
MANAGED_CONFIGURATION_REJECTION_TABLE = Table(
    _CONFIGURATION_REJECTIONS,
    RowCodec(ManagedConfigurationRejectionRow, (*_CONFIGURATION_REJECTION_KEY_FIELDS, _CONFIGURATION_REJECTION_GENERATION)),
    KeyCodec(ManagedReadinessKey, _CONFIGURATION_REJECTION_KEY_FIELDS),
)


class ManagedActiveRevisionKey(Model):
    connector_id: str


class ManagedActiveRevision(ManagedActiveRevisionKey):
    revision_id: str
    source_sha256: str = ModelField(repr=False)
    profile_id: str


_ACTIVE_REVISION = TableIdentity("portable_managed_active_revisions")
ACTIVE_REVISION_CONNECTOR_ID = Field[ManagedActiveRevision, str](_ACTIVE_REVISION, "connector_id", TextCodec())
_ACTIVE_REVISION_ID = Field[ManagedActiveRevision, str](_ACTIVE_REVISION, "revision_id", TextCodec())
_ACTIVE_SOURCE_SHA = Field[ManagedActiveRevision, str](_ACTIVE_REVISION, "source_sha256", TextCodec())
_ACTIVE_PROFILE_ID = Field[ManagedActiveRevision, str](_ACTIVE_REVISION, "profile_id", TextCodec())
_ACTIVE_KEY_FIELDS = cast(tuple[Field[ManagedActiveRevision, object], ...], (ACTIVE_REVISION_CONNECTOR_ID,))
MANAGED_ACTIVE_REVISION_TABLE = Table(
    _ACTIVE_REVISION,
    RowCodec(ManagedActiveRevision, (*_ACTIVE_KEY_FIELDS, _ACTIVE_REVISION_ID, _ACTIVE_SOURCE_SHA, _ACTIVE_PROFILE_ID)),
    KeyCodec(ManagedActiveRevisionKey, _ACTIVE_KEY_FIELDS),
)


class ManagedTargetKey(Model):
    connector_id: str
    revision_id: str
    target_id: str

    @classmethod
    def for_revision(cls, connector_id: UUID, revision_id: UUID, target_id: str) -> Self:
        return cls(connector_id=str(connector_id), revision_id=str(revision_id), target_id=target_id)


class ManagedTargetRow(ManagedTargetKey):
    description: str


_HTTP_TARGETS = TableIdentity("portable_managed_http_targets")
HTTP_TARGET_CONNECTOR_ID = Field[ManagedTargetRow, str](_HTTP_TARGETS, "connector_id", TextCodec())
HTTP_TARGET_REVISION_ID = Field[ManagedTargetRow, str](_HTTP_TARGETS, "revision_id", TextCodec())
_HTTP_TARGET_ID = Field[ManagedTargetRow, str](_HTTP_TARGETS, "target_id", TextCodec())
_HTTP_TARGET_DESCRIPTION = Field[ManagedTargetRow, str](_HTTP_TARGETS, "description", TextCodec())
_HTTP_TARGET_KEY_FIELDS = cast(
    tuple[Field[ManagedTargetRow, object], ...], (HTTP_TARGET_CONNECTOR_ID, HTTP_TARGET_REVISION_ID, _HTTP_TARGET_ID),
)
MANAGED_HTTP_TARGET_TABLE = Table(
    _HTTP_TARGETS,
    RowCodec(ManagedTargetRow, (*_HTTP_TARGET_KEY_FIELDS, _HTTP_TARGET_DESCRIPTION)),
    KeyCodec(ManagedTargetKey, _HTTP_TARGET_KEY_FIELDS),
)


class ManagedHttpAuthenticationRow(ManagedTargetKey):
    origin: str
    authentication_type: str
    encrypted_bearer_token: str
    version: str


_HTTP_AUTHENTICATION = TableIdentity("portable_managed_http_authentication")
HTTP_AUTHENTICATION_CONNECTOR_ID = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "connector_id", TextCodec())
HTTP_AUTHENTICATION_REVISION_ID = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "revision_id", TextCodec())
HTTP_AUTHENTICATION_TARGET_ID = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "target_id", TextCodec())
_HTTP_AUTHENTICATION_ORIGIN = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "origin", TextCodec())
_HTTP_AUTHENTICATION_TYPE = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "authentication_type", TextCodec())
_HTTP_AUTHENTICATION_ENCRYPTED_TOKEN = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "encrypted_bearer_token", TextCodec())
_HTTP_AUTHENTICATION_VERSION = Field[ManagedHttpAuthenticationRow, str](_HTTP_AUTHENTICATION, "version", TextCodec())
_HTTP_AUTHENTICATION_KEY_FIELDS = cast(
    tuple[Field[ManagedHttpAuthenticationRow, object], ...],
    (HTTP_AUTHENTICATION_CONNECTOR_ID, HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID),
)
MANAGED_HTTP_AUTHENTICATION_TABLE = Table(
    _HTTP_AUTHENTICATION,
    RowCodec(ManagedHttpAuthenticationRow, (
        *_HTTP_AUTHENTICATION_KEY_FIELDS, _HTTP_AUTHENTICATION_ORIGIN, _HTTP_AUTHENTICATION_TYPE,
        _HTTP_AUTHENTICATION_ENCRYPTED_TOKEN, _HTTP_AUTHENTICATION_VERSION,
    )),
    KeyCodec(ManagedTargetKey, _HTTP_AUTHENTICATION_KEY_FIELDS),
)


class TargetBindingGeneration(ManagedTargetKey):
    generation: str


_GENERATIONS = TableIdentity("portable_http_binding_generations")
GENERATION_CONNECTOR = Field[TargetBindingGeneration, str](_GENERATIONS, "connector_id", TextCodec())
GENERATION_REVISION = Field[TargetBindingGeneration, str](_GENERATIONS, "revision_id", TextCodec())
GENERATION_TARGET = Field[TargetBindingGeneration, str](_GENERATIONS, "target_id", TextCodec())
_GENERATION = Field[TargetBindingGeneration, str](_GENERATIONS, "generation", TextCodec())
_GENERATION_KEY = cast(
    tuple[Field[TargetBindingGeneration, object], ...], (GENERATION_CONNECTOR, GENERATION_REVISION, GENERATION_TARGET),
)
HTTP_BINDING_GENERATIONS = Table(
    _GENERATIONS,
    RowCodec(TargetBindingGeneration, (*_GENERATION_KEY, _GENERATION)),
    KeyCodec(ManagedTargetKey, _GENERATION_KEY),
)


PORTABLE_MANAGED_CONNECTOR_TABLES = (
    CONFIGURATION_GENERATIONS,
    HTTP_BINDING_GENERATIONS,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_SUBMISSION_ACTOR_TABLE,
    MANAGED_CAPABILITY_DESCRIPTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_HTTP_TARGET_TABLE,
    MANAGED_HTTP_AUTHENTICATION_TABLE,
    MANAGED_READINESS_TABLE,
    MANAGED_TOOL_CATALOG_TABLE,
)
