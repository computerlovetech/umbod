from dataclasses import dataclass, field
from enum import Enum, auto
from hashlib import sha256
from json import dumps

from umbod.core.persistence import AllFields, DatabaseSession, Equals, Query, ReadSession, Unordered
from umbod.proxies import Model

from .models import EncryptedConnectorConfiguration
from .persistence.cipher import TextCipher
from .persistence.crypto import _configuration_plain_json
from .persistence.stores.schema import CONNECTOR_CONFIGURATION_CONNECTOR_ID, CONNECTOR_CONFIGURATION_TABLE
from .persistence.stores.service import save_configuration_in_session


class AbsentConfiguration(Enum):
    NOT_SAVED = auto()


@dataclass(frozen=True, slots=True)
class NativeSnapshot:
    revision: str
    configuration: Model | AbsentConfiguration = field(repr=False)


@dataclass(frozen=True, slots=True)
class NativeSettings:
    connector_id: str
    schema: type[Model]
    cipher: TextCipher

    def snapshot(self, ciphertext: str, configuration: Model | AbsentConfiguration) -> NativeSnapshot:
        payload = dumps([self.connector_id, self.schema.model_json_schema(), ciphertext], sort_keys=True)
        return NativeSnapshot(sha256(payload.encode()).hexdigest(), configuration)

    async def read(self, session: ReadSession) -> NativeSnapshot:
        row = await session.find_one(CONNECTOR_CONFIGURATION_TABLE, Query(
            Equals(CONNECTOR_CONFIGURATION_CONNECTOR_ID, self.connector_id), AllFields(), Unordered(),
        ))
        if row is None:
            return self.snapshot("", AbsentConfiguration.NOT_SAVED)
        current = self.schema.model_validate_json(self.cipher.decrypt(row.ciphertext), extra="forbid")
        return self.snapshot(row.ciphertext, current)

    async def save(self, session: DatabaseSession, candidate: Model) -> NativeSnapshot:
        ciphertext = self.cipher.encrypt(_configuration_plain_json(candidate))
        await save_configuration_in_session(session, CONNECTOR_CONFIGURATION_TABLE, EncryptedConnectorConfiguration(
            connector_id=self.connector_id, ciphertext=ciphertext,
        ))
        return self.snapshot(ciphertext, candidate)
