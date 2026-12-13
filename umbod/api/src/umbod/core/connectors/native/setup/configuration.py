from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from math import isfinite
from typing import Literal, cast

from pydantic import SecretStr, TypeAdapter, ValidationError
from umbod.core.configuration.models import EncryptedConnectorConfiguration
from umbod.core.configuration.persistence.cipher import TextCipher
from umbod.core.configuration.persistence.crypto import _configuration_plain_json
from umbod.core.configuration.persistence.stores.schema import (
    CONFIGURATION_GENERATIONS, CONNECTOR_CONFIGURATION_CONNECTOR_ID, CONNECTOR_CONFIGURATION_TABLE,
    CONNECTOR_CONFIGURATION_UPDATED_AT, GENERATION_CONNECTOR,
)
from umbod.core.configuration.persistence.stores.service import save_configuration_in_session
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorDefinitionFilter, ConnectorRegistry
from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import AllFields, DatabaseSession, Equals, Field, Fields, Query, ReadSession, Unordered
from umbod.proxies import Model

from .models import NativeField, NativeFreshCredentialsRequired, NativeInspection


class ConfigurationVersion(Model):
    updated_at: str


_VERSION = Fields(ConfigurationVersion, (cast(Field, CONNECTOR_CONFIGURATION_UPDATED_AT),))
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

    def _typed(self, settings: dict[str, str]) -> dict[str, object]:
        fields = self.definition.configuration_schema.model_fields
        return {
            name: TypeAdapter(fields[name].annotation).validate_python(value)
            if fields[name].annotation in (int, float, bool) else value
            for name, value in settings.items()
        }

    def proposal(self, settings: dict[str, str]) -> dict[str, str] | SetupFailure:
        if not settings.keys() <= self.public_names or len(dumps(settings).encode()) > 65536:
            return SetupFailure("ineligible")
        schema = self.definition.configuration_schema
        if not all(map(_single_line, settings.values())):
            return SetupFailure("ineligible")
        try:
            typed = self._typed(settings)
        except ValidationError:
            return SetupFailure("ineligible")
        if any(isinstance(v, float) and not isfinite(v) for v in typed.values()):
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

    async def current(self, session: ReadSession, cipher: TextCipher) -> dict[str, str] | SetupFailure:
        row = await session.find_one(CONNECTOR_CONFIGURATION_TABLE, Query(
            Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, self.connector_id), AllFields(), Unordered(),
        ))
        if row is None:
            return {}
        model = self.definition.configuration_schema.model_validate_json(cipher.decrypt(row.ciphertext))
        values = {}
        for item in self.inspection.fields:
            value = getattr(model, item.name)
            if item.secret:
                values[item.name] = value.get_secret_value()
            else:
                values[item.name] = _text(value)
                if not _single_line(values[item.name]):
                    return SetupFailure("ineligible")
        return values

    async def install(
        self, session: DatabaseSession, cipher: TextCipher, saved: dict[str, str], submitted: dict[str, str],
    ) -> str | SetupFailure | NativeFreshCredentialsRequired:
        if not submitted.keys() <= self.definition.configuration_schema.model_fields.keys():
            return SetupFailure("configuration_failed")
        secrets = {item.name for item in self.inspection.fields if item.secret}
        if not all(map(_single_line, submitted.values())) or any(not submitted[name].strip() for name in secrets & submitted.keys()):
            return SetupFailure("configuration_failed")
        try:
            model = self.definition.configuration_schema.model_validate(self._typed(saved | submitted))
        except ValidationError:
            return SetupFailure("configuration_failed")
        values = {name: getattr(model, name) for name in self.public_names}
        if any(isinstance(value, float) and not isfinite(value) for value in values.values()):
            return SetupFailure("configuration_failed")
        if saved and not secrets <= submitted.keys() and any(saved[k] != _text(v) for k, v in values.items()):
            return NativeFreshCredentialsRequired()
        ciphertext = cipher.encrypt(_configuration_plain_json(model))
        updated = await save_configuration_in_session(session, CONNECTOR_CONFIGURATION_TABLE, EncryptedConnectorConfiguration(
            connector_id=self.connector_id, ciphertext=ciphertext,
        ))
        return _revision(self.definition, updated)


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
    version = await session.find_one(CONNECTOR_CONFIGURATION_TABLE, Query(
        Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, connector_id), _VERSION, Unordered(),
    ))
    generation = await session.find_one(CONFIGURATION_GENERATIONS, Query(
        Equals(GENERATION_CONNECTOR, connector_id), AllFields(), Unordered(),
    ))
    previous = version.updated_at if version else ""
    revision = _revision(definition, generation.generation if generation else previous)
    return Snapshot(definition, NativeInspection(revision, version is not None, tuple(fields)))
