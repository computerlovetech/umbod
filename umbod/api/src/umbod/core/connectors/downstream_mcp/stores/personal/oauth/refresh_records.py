import hashlib
import json
from datetime import datetime

from pydantic import SecretStr, TypeAdapter

from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import AllOf, DatabaseSession, DeleteQuery, Equals, PersistenceDecodingError, UpsertCommand

from ....personal.connections import Authorized, PersonalConnection, PersonalConnectionKey
from ....personal.oauth.refresh import PersonalRefreshClaim, PersonalRefreshSuccessor
from ....personal.oauth.refresh.models import RefreshModel
from .refresh_schema import (
    PERSONAL_REFRESH_CONNECTOR_ID,
    PERSONAL_REFRESH_DOCUMENT,
    PERSONAL_REFRESH_NAMESPACE,
    PERSONAL_REFRESH_SUBJECT,
    PERSONAL_REFRESH_TABLE,
)
from ...queries import query_all
from ...schema import PersonalConnectionRecord, PersonalConnectionRecordKey


class UnsupportedRefreshClient(RefreshModel):
    key: PersonalConnectionKey
    revision: str


class RefreshedInventory(PersonalRefreshSuccessor):
    previous_inventory: str
    inventory: str


type RefreshRecord = PersonalRefreshClaim | PersonalRefreshSuccessor | RefreshedInventory | UnsupportedRefreshClient
_REFRESH_RECORD = TypeAdapter(RefreshRecord)


def refresh_filter(key: PersonalConnectionKey) -> AllOf:
    return AllOf((Equals(PERSONAL_REFRESH_NAMESPACE, key.principal.namespace), Equals(PERSONAL_REFRESH_SUBJECT, key.principal.subject), Equals(PERSONAL_REFRESH_CONNECTOR_ID, key.connector_id)))


async def load_refresh(session: DatabaseSession, cipher: TextCipher, key: PersonalConnectionKey) -> PersonalRefreshClaim | None:
    record = await load_refresh_record(session, cipher, key)
    return record if isinstance(record, PersonalRefreshClaim) else None


async def load_refresh_record(session: DatabaseSession, cipher: TextCipher, key: PersonalConnectionKey) -> RefreshRecord | None:
    row = await session.find_one(PERSONAL_REFRESH_TABLE, query_all(refresh_filter(key)))
    if row is None:
        return None
    claim = _REFRESH_RECORD.validate_json(cipher.decrypt(row.document))
    if claim.key != key or (row.namespace, row.subject, row.connector_id) != (key.principal.namespace, key.principal.subject, key.connector_id) or (isinstance(claim, PersonalRefreshClaim) and claim.grant.key != key):
        raise PersistenceDecodingError(
            PERSONAL_REFRESH_TABLE.name,
            PERSONAL_REFRESH_DOCUMENT.name,
            ValueError("Invalid refresh ownership"),
        )
    return claim


async def clear_refresh(session: DatabaseSession, key: PersonalConnectionKey) -> None:
    await session.delete(PERSONAL_REFRESH_TABLE, DeleteQuery(refresh_filter(key)))


def serialize_refresh(value: object) -> str:
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError("Invalid refresh document")


async def save_refresh(session: DatabaseSession, cipher: TextCipher, claim: RefreshRecord) -> None:
    key = PersonalConnectionRecordKey(namespace=claim.key.principal.namespace, subject=claim.key.principal.subject, connector_id=claim.key.connector_id)
    await session.upsert(PERSONAL_REFRESH_TABLE, UpsertCommand(key=key, row=PersonalConnectionRecord(**key.model_dump(), document=cipher.encrypt(json.dumps(claim.model_dump(mode="python"), default=serialize_refresh)))))


async def matching_refresh(session: DatabaseSession, cipher: TextCipher, connection: PersonalConnection, now: datetime) -> PersonalRefreshClaim | None:
    claim = await load_refresh(session, cipher, connection.key)
    if claim is None or not isinstance(connection.authorization, Authorized) or claim.credential_fingerprint != hashlib.sha256(connection.authorization.authorization.get_secret_value().encode()).hexdigest():
        return None
    if claim.status == "preparing" and claim.deadline <= now:
        return None
    return claim
