from dataclasses import dataclass

from pydantic import SecretStr, TypeAdapter, ValidationError

from umbod.core.configuration.admin import AbsentConfiguration, NativeSettings, NativeSnapshot
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorRegistry
from umbod.core.persistence import Database, ReadSession, TransactionMode
from umbod.proxies import Model


class ConfigurationConflict(Exception):
    pass


@dataclass(frozen=True)
class NativeConfiguration:
    definition: ConnectorDefinition
    registry: ConnectorRegistry
    database: Database
    settings: NativeSettings

    async def read(self) -> NativeSnapshot:
        async with self.database.read_session() as session:
            return await self._current(session)

    async def check(self, values: dict[str, str | int | float | bool], expected: str) -> ConnectorConfigurationCheckResult:
        validated = self._candidate(await self.read(), values, expected)
        result = self.registry.check_configuration(self.definition.metadata.id, validated)
        secrets = [
            value.get_secret_value() for name in self.settings.schema.model_fields
            if isinstance(value := getattr(validated, name), SecretStr) and value.get_secret_value()
        ]
        messages = [result.message or "", *result.field_messages.keys(), *result.field_messages.values()]
        if any(secret in message for secret in secrets for message in messages):
            return ConnectorConfigurationCheckResult(valid=result.valid)
        return result

    async def save(self, values: dict[str, str | int | float | bool], expected: str) -> NativeSnapshot:
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            validated = self._candidate(await self._current(session), values, expected)
            return await self.settings.save(session, validated)

    async def _current(self, session: ReadSession) -> NativeSnapshot:
        try:
            return await self.settings.read(session)
        except ValidationError:
            raise ConfigurationConflict() from None

    def _candidate(self, snapshot: NativeSnapshot, values: dict[str, str | int | float | bool], expected: str) -> Model:
        if expected and snapshot.revision != expected:
            raise ConfigurationConflict()
        current = snapshot.configuration
        retained = {
            name: getattr(current, name) for name, info in self.settings.schema.model_fields.items()
            if current is not AbsentConfiguration.NOT_SAVED and (not info.is_required() or isinstance(getattr(current, name), SecretStr))
        }
        typed = dict(values)
        for name, value in values.items():
            annotation = self.settings.schema.model_fields[name].annotation
            if isinstance(value, str) and annotation in (int, float, bool):
                typed[name] = TypeAdapter(annotation, config={"allow_inf_nan": False}).validate_python(value)
        return self.settings.schema.model_validate(retained | typed, extra="forbid", strict=True)
