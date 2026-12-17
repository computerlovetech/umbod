from pydantic import ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.persistence import AllOf, Database, Equals, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession

from ..personal.connections import PersonalConnectionKey
from ..personal.tools import (
    PersonalRuntimeUnavailable,
    PersonalToolDiscoveryQuery,
    PersonalToolObservation,
    PersonalToolRecord,
    contract_fingerprint,
)
from .personal_binding_policy import PersonalAuthorizationBindingPolicy, ProjectedPersonalBinding
from .personal_tools_schema import PERSONAL_TOOL_OBSERVATION_TABLE, PERSONAL_TOOL_OBSERVATION_NAMESPACE, PERSONAL_TOOL_OBSERVATION_SUBJECT, PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID
from .queries import query_all


class PersonalToolDiscoveryStore:
    def __init__(self, database: Database, cipher: TextCipher, binding_policy: PersonalAuthorizationBindingPolicy) -> None:
        self._database = database
        self._cipher = cipher
        self._binding_policy = binding_policy

    async def read_discoverable(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        return await self._read(query, executable_only=False)

    async def read_available(self, query: PersonalToolDiscoveryQuery) -> tuple[PersonalToolRecord, ...]:
        return await self._read(query, executable_only=True)

    async def _read(self, query: PersonalToolDiscoveryQuery, *, executable_only: bool) -> tuple[PersonalToolRecord, ...]:
        try:
            async with self._database.read_session() as session:
                records = await self._read_snapshot(session, query, executable_only=executable_only)
        except (PersistenceBusyError, PersistenceOperationError):
            unavailable = PersonalRuntimeUnavailable("Personal tools are temporarily unavailable")
        else:
            return records
        raise unavailable from None

    async def _read_snapshot(self, session: ReadSession, query: PersonalToolDiscoveryQuery, *, executable_only: bool) -> tuple[PersonalToolRecord, ...]:
        records: list[PersonalToolRecord] = []
        for definition in query.definitions:
            if not definition.is_personal or not self._binding_policy.supports(definition):
                continue
            key = PersonalConnectionKey(principal=query.principal, connector_id=definition.connector_id)
            state = await self._binding_policy.read_projected_binding(session, key, query.now)
            if not isinstance(state, ProjectedPersonalBinding) or state.key != key:
                continue
            if state.endpoint_url != definition.endpoint_url or state.inventory_valid_from > query.now or state.inventory_expires_at <= state.inventory_valid_from:
                continue
            if executable_only and (not state.usable or state.inventory_expires_at <= query.now):
                continue
            observation = await self._observation(session, key)
            if observation is None or observation.configuration_revision != state.configuration_revision:
                continue
            if executable_only and (observation.expires_at <= query.now or observation.authorization_revision != state.authorization_revision):
                continue
            if _observation_conflicts_with_authorization(observation, state):
                continue
            records.extend(PersonalToolRecord(definition=definition, tool=tool, inventory_revision=observation.inventory_revision, fingerprint=contract_fingerprint(tool)) for tool in observation.tools)
        return tuple(records)

    async def _observation(self, session: ReadSession, key: PersonalConnectionKey) -> PersonalToolObservation | None:
        try:
            row = await session.find_one(PERSONAL_TOOL_OBSERVATION_TABLE, query_all(AllOf((Equals(PERSONAL_TOOL_OBSERVATION_NAMESPACE, key.principal.namespace), Equals(PERSONAL_TOOL_OBSERVATION_SUBJECT, key.principal.subject), Equals(PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID, key.connector_id)))))
        except PersistenceDecodingError:
            return None
        if row is None or (row.namespace, row.subject, row.connector_id) != (key.principal.namespace, key.principal.subject, key.connector_id):
            return None
        try:
            observation = PersonalToolObservation.model_validate_json(self._cipher.decrypt(row.document))
        except (ConnectorConfigurationDecryptionError, ValidationError):
            return None
        return observation if observation.key == key else None


def _observation_conflicts_with_authorization(
    observation: PersonalToolObservation, state: ProjectedPersonalBinding,
) -> bool:
    if observation.authorization_revision == state.authorization_revision:
        return observation.expires_at <= state.inventory_valid_from or observation.expires_at > state.inventory_expires_at
    return observation.authorization_revision != state.expected_authorization_revision