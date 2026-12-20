from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from typing import Literal

from pydantic import SecretStr, ValidationError

from umbod.core.configuration.admin import AbsentConfiguration, NativeSettings, native_version
from umbod.core.configuration.persistence.cipher import TextCipher
from umbod.core.connectors.configuration_submission import ConfigurationInvalid
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.connectors.native.validation import CheckedConfiguration, NativeCandidate, prepare_candidate, typed_values
from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import DatabaseSession, ReadSession
from umbod.proxies import Model

from .models import NativeField, NativeInspection


_TYPES: dict[type, Literal["string", "integer", "number", "boolean"]] = {
    str: "string", int: "integer", float: "number", bool: "boolean", SecretStr: "string",
}


def _text(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def _single_line(value: str) -> bool:
    return "\r" not in value and "\n" not in value and "\x00" not in value


def _revision(definition: ConnectorDefinition, version: str) -> str:
    schema = definition.configuration_schema.model_json_schema()
    payload = dumps([definition.metadata.id, definition.metadata.display_name, schema, version], sort_keys=True)
    return sha256(payload.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Snapshot:
    definition: ConnectorDefinition
    inspection: NativeInspection

    @property
    def connector_id(self) -> str:
        return self.definition.metadata.id

    @property
    def public_names(self) -> set[str]:
        return {item.name for item in self.inspection.fields if not item.secret}

    def proposal(self, settings: dict[str, str]) -> dict[str, str] | SetupFailure:
        if not settings.keys() <= self.public_names or len(dumps(settings).encode()) > 65536:
            return SetupFailure("ineligible")
        schema = self.definition.configuration_schema
        if not all(map(_single_line, settings.values())):
            return SetupFailure("ineligible")
        try:
            typed = typed_values(schema, settings)
        except (ConfigurationInvalid, ValidationError):
            return SetupFailure("ineligible")
        try:
            schema.model_validate(typed)
        except ValidationError as error:
            if any(
                issue["type"] != "missing" or not issue["loc"] or issue["loc"][0] in settings
                for issue in error.errors(include_input=False)
            ):
                return SetupFailure("ineligible")
        return {key: _text(value) for key, value in typed.items()}

    async def current(self, session: ReadSession, cipher: TextCipher) -> Model | AbsentConfiguration | SetupFailure:
        settings = NativeSettings(self.connector_id, self.definition.configuration_schema, cipher)
        model = (await settings.read(session)).configuration
        if not all(map(_single_line, self.public_settings(model).values())):
            return SetupFailure("ineligible")
        return model

    def public_settings(self, model: Model | AbsentConfiguration) -> dict[str, str]:
        if model is AbsentConfiguration.NOT_SAVED:
            return {}
        return {name: _text(getattr(model, name)) for name in self.public_names}

    def candidate(self, saved: Model | AbsentConfiguration, submitted: dict[str, str]) -> NativeCandidate:
        if not all(map(_single_line, submitted.values())):
            raise ConfigurationInvalid()
        return prepare_candidate(
            self.definition, self.inspection.revision, saved, submitted, retain_public=True,
        )

    async def install(
        self, session: DatabaseSession, cipher: TextCipher, checked: CheckedConfiguration,
    ) -> str | SetupFailure:
        candidate = checked.candidate
        if candidate.version != self.inspection.revision or candidate.connector_id != self.connector_id:
            return SetupFailure("ineligible")
        settings = NativeSettings(self.connector_id, self.definition.configuration_schema, cipher)
        saved = await settings.save(session, candidate.configuration)
        return _revision(self.definition, saved.generation)


async def snapshot(
    session: ReadSession, registry: ConnectorRegistry, connector_id: str, *, credential_encryption_available: bool,
) -> Snapshot | SetupFailure:
    definition = registry.get_connector_definition(connector_id, ConnectorDefinitionFilter(availability="available"))
    if definition is None:
        return SetupFailure("not_found")
    fields = []
    for name, info in definition.configuration_schema.model_fields.items():
        if info.annotation not in _TYPES or info.validation_alias or info.serialization_alias or info.exclude:
            return SetupFailure("ineligible")
        fields.append(NativeField(
            name=name, type=_TYPES[info.annotation], required=info.is_required(), secret=info.annotation is SecretStr,
        ))
    if not fields:
        return SetupFailure("ineligible")
    if not credential_encryption_available and any(item.secret for item in fields):
        return SetupFailure("unavailable")
    version, saved = await native_version(session, connector_id)
    return Snapshot(definition, NativeInspection(_revision(definition, version), saved, tuple(fields)))
