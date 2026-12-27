from typing import Annotated, Literal, NotRequired, TypedDict, get_args, get_origin

from fastapi import HTTPException
from pydantic import ConfigDict, Field, FiniteFloat, PydanticInvalidForJsonSchema, SecretStr, TypeAdapter, ValidationError, with_config

from umbod.core.administrator.connectors.native_configuration import NativeConfiguration
from umbod.core.capabilities.descriptions import ConnectorKind
from umbod.core.configuration.admin import AbsentConfiguration, NativeSnapshot
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition, StaticBearerConnectorDefinition, StaticTokenHeaderType,
)
from umbod.core.connectors.portable.managed.administration import PortableRuntimeDiagnostic
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejectionCode, ManagedConnectorConfiguration, SavedConfiguration,
)
from umbod.proxies import Model

from .downstream_mcp.errors import DownstreamMcpErrorDetail
from .downstream_mcp.schemas import ConnectorMetadataPatchRequest


class InvalidConfiguration(Model):
    code: Literal[
        "invalid_configuration_request", "configuration_invalid", "fresh_credentials_required", "unknown_field", "configuration_too_large",
    ]


class PortableFieldError(Model):
    code: ConfigurationFieldRejectionCode
    field: str


class NativeFieldError(Model):
    loc: list[str | int]
    msg: str
    type: str


class ConfigurationValidationResponse(Model):
    detail: InvalidConfiguration | PortableFieldError | list[NativeFieldError] | DownstreamMcpErrorDetail


class ConfigurationStateConflict(Model):
    code: Literal["configuration_changed", "unsupported_configuration_schema", "unsupported_configuration_value"]


class PortableCheckConflict(Model):
    code: Literal["portable_runtime_not_eligible"]
    reason: PortableRuntimeDiagnostic


class ConfigurationConflictResponse(Model):
    detail: ConfigurationStateConflict | PortableCheckConflict | DownstreamMcpErrorDetail


Scalar = str | int | FiniteFloat | bool


class ConfigurationInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    configuration: dict[str, Scalar] = Field(
        repr=False, description=(
            "Submit public fields (strings except native numeric and boolean fields) and any new writeOnly strings. Omit configured secrets to retain them. "
            "Blank, null and masked secrets are invalid. Only switching shared MCP to auth_mode none clears a token. "
            "Portable settings replace the public object; dropping saved optional fields requires expected_revision."
        ),
    )
    expected_revision: str = Field(
        default_factory=str, pattern="^[0-9a-f]{64}$",
        description="Optional native or portable configuration precondition. Omit for downstream MCP.",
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
    return {"anyOf": [
        {**ConfigurationInput.model_json_schema(), "description": "Native connector settings."},
        {**downstream, "description": "Downstream MCP settings and optional metadata, saved atomically."},
    ]}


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


_PROPERTY = TypeAdapter(ConfigurationProperty)
_NATIVE_TYPES = {str: "string", SecretStr: "string", int: "integer", float: "number", bool: "boolean"}


def native_schema(schema: type[Model]) -> ConfigurationSchema:
    try:
        document = schema.model_json_schema()
    except PydanticInvalidForJsonSchema:
        raise HTTPException(409, detail={"code": "unsupported_configuration_schema"}) from None
    properties: dict[str, ConfigurationProperty] = {}
    for name, info in schema.model_fields.items():
        field = document["properties"].get(name, {})
        secret = info.annotation is SecretStr
        if (
            info.validation_alias or info.serialization_alias or info.exclude
            or (get_origin(info.annotation) is not Literal and (
                info.annotation not in _NATIVE_TYPES or field.get("type") != _NATIVE_TYPES[info.annotation]
            ))
            or field.get("writeOnly", False) != secret
            or field.get("format") not in (None, "password" if secret else "uri")
        ):
            raise HTTPException(409, detail={"code": "unsupported_configuration_schema"})
        prop = {**field, "title": field.get("title", name), "writeOnly": secret}
        if "const" in prop:
            prop["enum"] = [prop.pop("const")]
        if secret:
            prop.pop("format", None)
            prop.pop("default", None)
            if "enum" in prop:
                raise HTTPException(409, detail={"code": "unsupported_configuration_schema"})
            prop["minLength"] = max(1, prop.get("minLength", 0))
        try:
            properties[name] = _PROPERTY.validate_python(prop)
        except ValidationError:
            raise HTTPException(409, detail={"code": "unsupported_configuration_schema"}) from None
    return ConfigurationSchema(properties=properties, required=document.get("required", []))


def native_response(
    target: NativeConfiguration, schema: ConfigurationSchema, snapshot: NativeSnapshot,
) -> ConfigurationResponse:
    metadata = target.definition.metadata
    current = snapshot.configuration
    values: dict[str, Scalar] = {}
    secrets: list[str] = []
    if current is not AbsentConfiguration.NOT_SAVED:
        for name, field in schema.properties.items():
            value = getattr(current, name)
            if field["writeOnly"]:
                if isinstance(value, SecretStr) and value.get_secret_value():
                    secrets.append(name)
            elif type(value) in (str, bool, int, float):
                values[name] = value
            else:
                raise HTTPException(409, detail={"code": "unsupported_configuration_value"})
    return ConfigurationResponse(
        resource=Resource(kind="native", id=metadata.id), display_name=metadata.display_name,
        description=metadata.description, configured=current is not AbsentConfiguration.NOT_SAVED, schema=schema,
        values=values, configured_secrets=secrets, available_actions=["validate", "save"], revision=snapshot.revision,
    )


def portable_response(managed: ManagedConnectorConfiguration) -> ConfigurationResponse:
    connector = managed.connector
    saved = managed.configuration
    properties: dict[str, ConfigurationProperty] = {}
    for field in managed.fields:
        properties[field.name] = ConfigurationProperty(
            type="string", title=field.label, writeOnly=False, minLength=field.min_length, maxLength=field.max_length,
            description="Single-line text without CR or LF.",
        )
        if field.choices:
            properties[field.name]["enum"] = list(field.choices)
    return ConfigurationResponse(
        resource=Resource(kind="portable", id=str(connector.connector_id)), display_name=connector.name,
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
