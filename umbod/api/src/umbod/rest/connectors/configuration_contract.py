from typing import Annotated, Literal, NotRequired, TypedDict, get_args

from pydantic import ConfigDict, Field, FiniteFloat, TypeAdapter, with_config

from umbod.core.capabilities.descriptions import ConnectorKind
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition, StaticBearerConnectorDefinition, StaticTokenHeaderType,
)
from umbod.core.connectors.sdk.managed.administration import SdkRuntimeDiagnostic
from umbod.core.connectors.sdk.managed.catalog_models import (
    ConfigurationFieldRejectionCode, ManagedConnectorConfiguration, SavedConfiguration,
)
from umbod.proxies import Model

from .downstream_mcp.errors import DownstreamMcpErrorDetail
from .downstream_mcp.schemas import ConnectorMetadataPatchRequest


class InvalidConfiguration(Model):
    code: Literal[
        "invalid_configuration_request", "configuration_invalid", "unknown_field", "configuration_too_large",
    ]


class SdkFieldError(Model):
    code: ConfigurationFieldRejectionCode
    field: str


class ConfigurationValidationResponse(Model):
    detail: InvalidConfiguration | SdkFieldError | DownstreamMcpErrorDetail


class ConfigurationStateConflict(Model):
    code: Literal["configuration_changed"]


class SdkCheckConflict(Model):
    code: Literal["sdk_runtime_not_eligible"]
    reason: SdkRuntimeDiagnostic


class ConfigurationConflictResponse(Model):
    detail: ConfigurationStateConflict | SdkCheckConflict | DownstreamMcpErrorDetail


Scalar = str | int | FiniteFloat | bool


class ConfigurationInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    configuration: dict[str, Scalar] = Field(repr=False, description="Public settings of the declared scalar types.")
    expected_revision: str = Field(
        default_factory=str, pattern="^[0-9a-f]{64}$",
        description="Configuration precondition. Required when validating removal of saved optional SDK settings.",
    )


@with_config(ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True))
class DownstreamConfigurationInput(TypedDict):
    configuration: dict[str, str]
    metadata: NotRequired[ConnectorMetadataPatchRequest]


DOWNSTREAM_INPUT = TypeAdapter(DownstreamConfigurationInput)


def save_input_schema() -> dict[str, object]:
    downstream = DOWNSTREAM_INPUT.json_schema()
    metadata = downstream.pop("$defs")["ConnectorMetadataPatchRequest"]
    downstream["properties"]["metadata"] = {
        **metadata, "minProperties": 1, "allOf": [{"additionalProperties": {"type": "string"}}],
    }
    return {**downstream, "description": "Downstream MCP settings and optional metadata, saved atomically."}


class Resource(Model):
    kind: ConnectorKind
    id: str


@with_config(ConfigDict(strict=True, extra="forbid"))
class ConfigurationProperty(TypedDict):
    type: Literal["string", "number", "integer", "boolean"]
    title: str
    writeOnly: bool
    minLength: NotRequired[Annotated[int, Field(ge=0)]]
    maxLength: NotRequired[Annotated[int, Field(ge=0)]]
    enum: NotRequired[list[Scalar]]
    default: NotRequired[Scalar]
    pattern: NotRequired[str]
    minimum: NotRequired[int | FiniteFloat]
    maximum: NotRequired[int | FiniteFloat]
    exclusiveMinimum: NotRequired[int | FiniteFloat]
    exclusiveMaximum: NotRequired[int | FiniteFloat]
    multipleOf: NotRequired[int | FiniteFloat]
    format: NotRequired[Literal["uri"]]
    description: NotRequired[str]


class ConfigurationSchema(Model):
    type: Literal["object"] = "object"
    properties: dict[str, ConfigurationProperty]
    required: list[str]
    additionalProperties: Literal[False] = False


class ConfigurationResponse(Model):
    resource: Resource
    display_name: str
    description: str
    configured: bool
    schema_: ConfigurationSchema = Field(
        alias="schema", description=(
            "Closed scalar JSON Schema subset: strings, booleans, integers, numbers, titles, required, defaults, "
            "bounds, multipleOf, lengths, pattern, enum, URI format and writeOnly. Connector checks also apply."
        ),
    )
    values: dict[str, Scalar] = Field(repr=False)
    configured_secrets: list[str]
    available_actions: list[Literal["validate", "save"]]
    revision: str = Field(default_factory=str, exclude_if=lambda value: not value, pattern="^[0-9a-f]{64}$")


def sdk_response(managed: ManagedConnectorConfiguration) -> ConfigurationResponse:
    connector = managed.connector
    saved = managed.configuration
    properties: dict[str, ConfigurationProperty] = {}
    for field in managed.fields:
        definition = ConfigurationProperty(type=field.type, title=field.label, writeOnly=False)
        if field.min_length is not None and field.max_length is not None:
            definition["minLength"] = field.min_length
            definition["maxLength"] = field.max_length
            definition["description"] = "Single-line text without CR or LF."
        if field.minimum is not None:
            definition["minimum"] = field.minimum
        if field.maximum is not None:
            definition["maximum"] = field.maximum
        if field.choices:
            definition["enum"] = list(field.choices)
        properties[field.name] = definition
    return ConfigurationResponse(
        resource=Resource(kind="sdk", id=str(connector.connector_id)), display_name=connector.name,
        description=connector.description, configured=connector.configured,
        schema=ConfigurationSchema(properties=properties, required=[f.name for f in managed.fields if f.required]),
        values=saved.values if isinstance(saved, SavedConfiguration) else {}, configured_secrets=[],
        available_actions=["validate", "save"], revision=managed.revision,
    )


def downstream_response(definition: ConnectorDefinition) -> ConfigurationResponse:
    values = {"endpoint_url": definition.endpoint_url, "auth_mode": definition.auth_type}
    secrets = []
    if isinstance(definition, StaticBearerConnectorDefinition):
        values["header_type"] = definition.header_type
        if definition.custom_header_name:
            values["custom_header_name"] = definition.custom_header_name
        secrets.append("bearer_token")
    return ConfigurationResponse(
        resource=Resource(kind="downstream_mcp", id=definition.connector_id), display_name=definition.display_name,
        description=definition.capability_description, configured=True, available_actions=["save"],
        values=values, configured_secrets=secrets,
        schema=ConfigurationSchema(required=["endpoint_url", "auth_mode"], properties={
            "endpoint_url": ConfigurationProperty(
                type="string", title="Endpoint URL", writeOnly=False, format="uri", minLength=1,
                description="HTTPS or loopback HTTP, without user information or fragment.",
            ),
            "auth_mode": ConfigurationProperty(
                type="string", title="Authentication", writeOnly=False, enum=["none", "static_bearer"],
                description="none removes the token and forbids all header and credential fields.",
            ),
            "header_type": ConfigurationProperty(
                type="string", title="Header", writeOnly=False, enum=list(get_args(StaticTokenHeaderType)),
            ),
            "custom_header_name": ConfigurationProperty(
                type="string", title="Custom header", writeOnly=False, minLength=1,
                description="Required only for custom headers; Authorization is forbidden.",
            ),
            "bearer_token": ConfigurationProperty(
                type="string", title="Token", writeOnly=True, minLength=1,
                description="A fresh token is required when switching to static authentication or changing destination or header.",
            ),
        }),
    )
