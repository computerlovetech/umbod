from typing import cast

from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.core.persistence import Field, KeyCodec, RowCodec, Table, TableIdentity, TextCodec


class PersonalToolPolicyRecord(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str
    document: str


class PersonalToolPolicyKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str


PERSONAL_TOOL_POLICY_IDENTITY = TableIdentity("downstream_mcp_personal_tool_policies")
PERSONAL_TOOL_POLICY_CONNECTOR_ID = Field[PersonalToolPolicyRecord, str](
    PERSONAL_TOOL_POLICY_IDENTITY, "connector_id", TextCodec()
)
PERSONAL_TOOL_POLICY_DOCUMENT = Field[PersonalToolPolicyRecord, str](
    PERSONAL_TOOL_POLICY_IDENTITY, "document", TextCodec()
)
PERSONAL_TOOL_POLICY_TABLE = Table(
    PERSONAL_TOOL_POLICY_IDENTITY,
    RowCodec(PersonalToolPolicyRecord, cast(tuple[Field[PersonalToolPolicyRecord, object], ...], (
        PERSONAL_TOOL_POLICY_CONNECTOR_ID, PERSONAL_TOOL_POLICY_DOCUMENT,
    ))),
    KeyCodec(PersonalToolPolicyKey, cast(tuple[Field[PersonalToolPolicyRecord, object], ...], (
        PERSONAL_TOOL_POLICY_CONNECTOR_ID,
    ))),
)


class PersonalToolObservationRecord(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    subject: str
    connector_id: str
    document: str


class PersonalToolObservationRecordKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    namespace: str
    subject: str
    connector_id: str


PERSONAL_TOOL_OBSERVATION_IDENTITY = TableIdentity("downstream_mcp_personal_tool_observations")
PERSONAL_TOOL_OBSERVATION_NAMESPACE = Field[PersonalToolObservationRecord, str](
    PERSONAL_TOOL_OBSERVATION_IDENTITY, "namespace", TextCodec()
)
PERSONAL_TOOL_OBSERVATION_SUBJECT = Field[PersonalToolObservationRecord, str](
    PERSONAL_TOOL_OBSERVATION_IDENTITY, "subject", TextCodec()
)
PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID = Field[PersonalToolObservationRecord, str](
    PERSONAL_TOOL_OBSERVATION_IDENTITY, "connector_id", TextCodec()
)
PERSONAL_TOOL_OBSERVATION_DOCUMENT = Field[PersonalToolObservationRecord, str](
    PERSONAL_TOOL_OBSERVATION_IDENTITY, "document", TextCodec()
)
_PERSONAL_TOOL_OBSERVATION_KEY_FIELDS = cast(
    tuple[Field[PersonalToolObservationRecord, object], ...],
    (PERSONAL_TOOL_OBSERVATION_NAMESPACE, PERSONAL_TOOL_OBSERVATION_SUBJECT, PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID),
)
PERSONAL_TOOL_OBSERVATION_TABLE = Table(
    PERSONAL_TOOL_OBSERVATION_IDENTITY,
    RowCodec(
        PersonalToolObservationRecord,
        (*_PERSONAL_TOOL_OBSERVATION_KEY_FIELDS, PERSONAL_TOOL_OBSERVATION_DOCUMENT),
    ),
    KeyCodec(PersonalToolObservationRecordKey, _PERSONAL_TOOL_OBSERVATION_KEY_FIELDS),
)


class PersonalToolCatalogueScope(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str
    namespace: str
    configuration_revision: str
    endpoint_digest: str


class PersonalToolCatalogueKey(PersonalToolCatalogueScope):
    fingerprint: str


class PersonalToolCatalogueRecord(PersonalToolCatalogueKey):
    document: str


_CATALOGUE = TableIdentity("downstream_mcp_personal_tool_catalogue")
PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID = Field[PersonalToolCatalogueRecord, str](_CATALOGUE, "connector_id", TextCodec())
PERSONAL_TOOL_CATALOGUE_NAMESPACE = Field[PersonalToolCatalogueRecord, str](_CATALOGUE, "namespace", TextCodec())
PERSONAL_TOOL_CATALOGUE_REVISION = Field[PersonalToolCatalogueRecord, str](_CATALOGUE, "configuration_revision", TextCodec())
PERSONAL_TOOL_CATALOGUE_ENDPOINT = Field[PersonalToolCatalogueRecord, str](_CATALOGUE, "endpoint_digest", TextCodec())
_CATALOGUE_KEY_FIELDS = cast(
    tuple[Field[PersonalToolCatalogueRecord, object], ...],
    (
        PERSONAL_TOOL_CATALOGUE_CONNECTOR_ID,
        PERSONAL_TOOL_CATALOGUE_NAMESPACE,
        PERSONAL_TOOL_CATALOGUE_REVISION,
        PERSONAL_TOOL_CATALOGUE_ENDPOINT,
        Field(_CATALOGUE, "fingerprint", TextCodec()),
    ),
)
PERSONAL_TOOL_CATALOGUE_TABLE = Table(
    _CATALOGUE,
    RowCodec(PersonalToolCatalogueRecord, (*_CATALOGUE_KEY_FIELDS, Field(_CATALOGUE, "document", TextCodec()))),
    KeyCodec(PersonalToolCatalogueKey, _CATALOGUE_KEY_FIELDS),
)

