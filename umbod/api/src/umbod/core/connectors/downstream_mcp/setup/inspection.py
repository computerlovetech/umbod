from dataclasses import dataclass
from hashlib import sha256
from typing import cast

from pydantic import TypeAdapter, ValidationError

from umbod.core.connectors.setup import SetupFailure
from umbod.core.persistence import (
    AllFields, Database, DatabaseSession, Equals, Field, Fields, PersistenceBusyError, PersistenceDecodingError,
    PersistenceOperationError, Query, TransactionMode, Unordered,
)

from ..models import ConnectorDefinition
from ..stores.discovery_generation import discovery_generation
from ..stores.schema import (
    CONNECTOR_CREDENTIAL_CONNECTOR_ID, CONNECTOR_CREDENTIAL_TABLE, CONNECTOR_DEFINITION_CONNECTOR_ID,
    CONNECTOR_DEFINITION_TABLE, ConnectorCredentialKey, ConnectorCredentialRecord,
)

_DEFINITION = TypeAdapter(ConnectorDefinition)
_CREDENTIAL_KEY = Fields(
    ConnectorCredentialKey,
    cast(tuple[Field[ConnectorCredentialRecord, object], ...], (CONNECTOR_CREDENTIAL_CONNECTOR_ID,)),
)


@dataclass(frozen=True, slots=True)
class DownstreamSnapshot:
    definition: ConnectorDefinition
    revision: str
    credential_configured: bool


async def snapshot_in_session(session: DatabaseSession, connector_id: str) -> DownstreamSnapshot | SetupFailure:
    record = await session.find_one(CONNECTOR_DEFINITION_TABLE, Query(
        Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, connector_id), AllFields(), Unordered(),
    ))
    if not record:
        return SetupFailure("not_found")
    try:
        definition = _DEFINITION.validate_python(record.document)
    except ValidationError:
        return SetupFailure("unavailable")
    if definition.connector_id != connector_id:
        return SetupFailure("unavailable")
    generation = await discovery_generation(session, connector_id)
    revision = sha256(f"{connector_id}:{generation}".encode()).hexdigest()
    configured = definition.auth_type != "none" and not definition.is_personal and await session.find_one(
        CONNECTOR_CREDENTIAL_TABLE, Query(Equals(CONNECTOR_CREDENTIAL_CONNECTOR_ID, connector_id), _CREDENTIAL_KEY, Unordered()),
    ) is not None
    return DownstreamSnapshot(definition, revision, configured)


async def inspect_downstream_setup(database: Database, connector_id: str) -> DownstreamSnapshot | SetupFailure:
    try:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await snapshot_in_session(session, connector_id)
    except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        return SetupFailure("unavailable")
