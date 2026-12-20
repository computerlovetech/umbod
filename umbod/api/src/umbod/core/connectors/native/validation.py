from asyncio import to_thread
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite

from pydantic import SecretStr, TypeAdapter

from umbod.core.configuration.admin import AbsentConfiguration
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorRegistry
from umbod.proxies import Model


class FreshCredentialsRequired(ConfigurationInvalid):
    pass


type Values = Mapping[str, str | int | float | bool]


@dataclass(frozen=True, slots=True)
class NativeCandidate:
    connector_id: str
    version: str
    configuration: Model = field(repr=False)


@dataclass(frozen=True, slots=True)
class CheckedConfiguration:
    candidate: NativeCandidate


def typed_values(schema: type[Model], values: Values) -> dict[str, object]:
    if not values.keys() <= schema.model_fields.keys():
        raise ConfigurationInvalid()
    typed: dict[str, object] = dict(values)
    for name, value in values.items():
        annotation = schema.model_fields[name].annotation
        if isinstance(value, str) and annotation in (int, float, bool):
            typed[name] = TypeAdapter(annotation, config={"allow_inf_nan": False}).validate_python(value)
        if annotation is SecretStr and (not isinstance(value, str) or value.strip() in {"", "**********"}):
            raise ConfigurationInvalid()
    return typed


def prepare_candidate(
    definition: ConnectorDefinition, version: str, current: Model | AbsentConfiguration,
    values: Values, *, retain_public: bool,
) -> NativeCandidate:
    schema = definition.configuration_schema
    typed = typed_values(schema, values)
    secrets = {name for name, info in schema.model_fields.items() if info.annotation is SecretStr}
    retained = {
        name: getattr(current, name) for name, info in schema.model_fields.items()
        if current is not AbsentConfiguration.NOT_SAVED and (retain_public or not info.is_required() or name in secrets)
    }
    candidate = schema.model_validate(retained | typed, extra="forbid", strict=True)
    public = schema.model_fields.keys() - secrets
    if any(isinstance(value := getattr(candidate, name), float) and not isfinite(value) for name in public):
        raise ConfigurationInvalid()
    if current is not AbsentConfiguration.NOT_SAVED and secrets - values.keys():
        if any(getattr(current, name) != getattr(candidate, name) for name in public):
            raise FreshCredentialsRequired()
    return NativeCandidate(definition.metadata.id, version, candidate)


async def validate_candidate(registry: ConnectorRegistry, candidate: NativeCandidate) -> CheckedConfiguration:
    try:
        result = await to_thread(
            registry.check_configuration, candidate.connector_id, candidate.configuration.model_copy(deep=True),
        )
        valid = result.valid
    except Exception:
        raise ConfigurationUnavailable() from None
    if valid is not True:
        raise ConfigurationInvalid()
    return CheckedConfiguration(candidate)
