from dataclasses import dataclass
from functools import partial

from pydantic import ValidationError

from umbod.core.configuration.admin import NativeSettings, NativeSnapshot, native_version
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, submit_configuration
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.registry import ConnectorDefinition, ConnectorRegistry
from umbod.core.connectors.native.validation import (
    CheckedConfiguration, NativeCandidate, Values, prepare_candidate, validate_candidate,
)
from umbod.core.persistence import Database, ReadSession, TransactionMode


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

    async def check(self, values: Values, expected: str) -> ConnectorConfigurationCheckResult:
        candidate = await self._prepare(values, expected)
        try:
            await validate_candidate(self.registry, candidate)
        except ConfigurationInvalid:
            return ConnectorConfigurationCheckResult(valid=False, message="Check the settings and credentials.")
        return ConnectorConfigurationCheckResult(valid=True)

    async def save(self, values: Values, expected: str) -> NativeSnapshot:
        return await submit_configuration(
            prepare=partial(self._prepare, values, expected),
            validate=partial(validate_candidate, self.registry),
            commit=self._commit,
        )

    async def _prepare(self, values: Values, expected: str) -> NativeCandidate:
        snapshot = await self.read()
        if expected and snapshot.revision != expected:
            raise ConfigurationConflict()
        return prepare_candidate(
            self.definition, snapshot.generation, snapshot.configuration, values, retain_public=False,
        )

    async def _commit(self, checked: CheckedConfiguration) -> NativeSnapshot:
        candidate = checked.candidate
        async with self.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            generation, _ = await native_version(session, candidate.connector_id)
            if generation != candidate.version:
                raise ConfigurationConflict()
            return await self.settings.save(session, candidate.configuration)

    async def _current(self, session: ReadSession) -> NativeSnapshot:
        try:
            return await self.settings.read(session)
        except ValidationError:
            raise ConfigurationConflict() from None
