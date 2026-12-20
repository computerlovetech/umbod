from dataclasses import dataclass, field
from enum import Enum, auto
from hashlib import sha256
from json import dumps
from typing import cast

from umbod.core.persistence import AllFields, DatabaseSession, Equals, Field, Fields, Query, ReadSession, Unordered
from umbod.proxies import Model

from .models import EncryptedConnectorConfiguration
from .persistence.cipher import TextCipher
from .persistence.crypto import _configuration_plain_json
from .persistence.stores.schema import (
    CONFIGURATION_GENERATIONS, CONNECTOR_CONFIGURATION_CONNECTOR_ID, CONNECTOR_CONFIGURATION_TABLE,
    CONNECTOR_CONFIGURATION_UPDATED_AT, GENERATION_CONNECTOR,
)
from .persistence.stores.service import save_configuration_in_session


class ConfigurationVersion(Model):
    updated_at: str


_VERSION = Fields(ConfigurationVersion, (cast(Field, CONNECTOR_CONFIGURATION_UPDATED_AT),))


async def _generation(session: ReadSession, connector_id: str, previous: str) -> str:
    generation = await session.find_one(CONFIGURATION_GENERATIONS, Query(
        Equals(GENERATION_CONNECTOR, connector_id), AllFields(), Unordered(),
    ))
    return generation.generation if generation else previous


async def native_version(session: ReadSession, connector_id: str) -> tuple[str, bool]:
    version = await session.find_one(CONNECTOR_CONFIGURATION_TABLE, Query(
        Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, connector_id), _VERSION, Unordered(),
    ))
    generation = await _generation(session, connector_id, version.updated_at if version else "")
    return generation, version is not None


class AbsentConfiguration(Enum):
    NOT_SAVED = auto()


@dataclass(frozen=True, slots=True)
class NativeSnapshot:
    revision: str
    generation: str
    configuration: Model | AbsentConfiguration = field(repr=False)


@dataclass(frozen=True, slots=True)
class NativeSettings:
    connector_id: str
    schema: type[Model]
    cipher: TextCipher

    def snapshot(self, ciphertext: str, generation: str, configuration: Model | AbsentConfiguration) -> NativeSnapshot:
        payload = dumps([self.connector_id, self.schema.model_json_schema(), ciphertext], sort_keys=True)
        return NativeSnapshot(sha256(payload.encode()).hexdigest(), generation, configuration)

    async def read(self, session: ReadSession) -> NativeSnapshot:
        row = await session.find_one(CONNECTOR_CONFIGURATION_TABLE, Query(
            Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, self.connector_id), AllFields(), Unordered(),
        ))
        version = await _generation(session, self.connector_id, row.updated_at if row else "")
        if row is None:
            return self.snapshot("", version, AbsentConfiguration.NOT_SAVED)
        current = self.schema.model_validate_json(self.cipher.decrypt(row.ciphertext), extra="forbid")
        return self.snapshot(row.ciphertext, version, current)

    async def save(self, session: DatabaseSession, candidate: Model) -> NativeSnapshot:
        ciphertext = self.cipher.encrypt(_configuration_plain_json(candidate))
        generation = await save_configuration_in_session(session, CONNECTOR_CONFIGURATION_TABLE, EncryptedConnectorConfiguration(
            connector_id=self.connector_id, ciphertext=ciphertext,
        ))
        return self.snapshot(ciphertext, generation, candidate)
