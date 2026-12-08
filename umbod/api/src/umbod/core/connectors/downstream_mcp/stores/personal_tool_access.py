from collections.abc import Callable
from datetime import datetime
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from umbod.core.configuration.exceptions import ConnectorConfigurationDecryptionError
from umbod.core.configuration.persistence import TextCipher
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import (
    AllOf,
    Database,
    DatabaseSession,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    TransactionMode,
    UpsertCommand,
)

from ..personal.connections import PersonalConnectionKey, RejectPersonalAuthorization
from ..personal.tools import (
    AdmitPersonalTool,
    MissingInventoryRevision,
    PersonalAuthorizationRequired,
    PersonalDiscoveryAdmission,
    PersonalInventoryRefreshRequired,
    PersonalInventoryRevision,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeBinding,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
    PersonalToolAdmission,
    PersonalToolObservation,
    PresentInventoryRevision,
    SavePersonalToolObservation,
    contract_fingerprint,
)
from .personal_authorization_rejections import record_rejection
from .personal_runtime_authorizations import (
    load_personal_runtime_binding,
    load_saved_personal_runtime_target,
    require_personal_runtime_grant_usable,
)
from .personal_discovery_projection import AvailableDiscovery, DISCOVERY_AVAILABILITY_ADAPTER, discovery_filter
from .personal_discovery_schema import PERSONAL_DISCOVERY_TABLE
from .queries import query_all as _query
from .personal_tools_schema import (
    PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID,
    PERSONAL_TOOL_OBSERVATION_NAMESPACE,
    PERSONAL_TOOL_OBSERVATION_SUBJECT,
    PERSONAL_TOOL_OBSERVATION_TABLE,
    PersonalToolObservationRecord,
    PersonalToolObservationRecordKey,
)

_OBSERVATION_DOCUMENT_ADAPTER = TypeAdapter(dict[str, object])


class EncryptedPersonalToolAccessStore:
    def __init__(self, database: Database, cipher: TextCipher) -> None:
        self._database = database
        self._cipher = cipher

    async def reject_authorization(self, command: RejectPersonalAuthorization) -> None:
        await record_rejection(self._database, self._cipher, command)

    async def _observation(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery) -> PersonalToolObservation | None:
        row = await session.find_one(PERSONAL_TOOL_OBSERVATION_TABLE, _query(AllOf((Equals(PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID, query.key.connector_id), Equals(PERSONAL_TOOL_OBSERVATION_NAMESPACE, query.key.principal.namespace), Equals(PERSONAL_TOOL_OBSERVATION_SUBJECT, query.key.principal.subject)))))
        if row is None:
            return None
        if (row.namespace, row.subject, row.connector_id) != (query.key.principal.namespace, query.key.principal.subject, query.key.connector_id):
            raise PersonalRuntimeUnavailable("Personal inventory unavailable")
        document = _OBSERVATION_DOCUMENT_ADAPTER.validate_json(self._cipher.decrypt(row.document))
        if PersonalConnectionKey.model_validate(document.get("key")) != query.key:
            raise PersonalRuntimeUnavailable("Personal inventory unavailable")
        try:
            return PersonalToolObservation.model_validate(document)
        except ValidationError:
            return None

    async def _inventory_revision(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery) -> PersonalInventoryRevision:
        observation = await self._observation(session, query)
        if observation is None:
            return MissingInventoryRevision(kind="missing")
        return PresentInventoryRevision(kind="present", revision=observation.inventory_revision)

    async def _prepare_discovery(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery
    ) -> PersonalDiscoveryAdmission:
        binding = await load_personal_runtime_binding(session, self._cipher, query)
        await require_personal_runtime_grant_usable(session, self._cipher, query, binding)
        try:
            revision = await self._inventory_revision(session, query)
        except Exception:
            raise PersonalRuntimeUnavailable("Personal inventory unavailable") from None
        return PersonalDiscoveryAdmission(query=query, binding=binding, inventory_revision=revision)

    async def admit_discovery(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalDiscoveryAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._prepare_discovery(session, query)

    async def acquire(
        self, admission: PersonalDiscoveryAdmission | PersonalToolAdmission, clock: Callable[[], datetime]
    ) -> PersonalRuntimeTarget:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            now = clock()
            if isinstance(admission, PersonalDiscoveryAdmission):
                query = admission.query.model_copy(update={"now": now})
                current = await self._prepare_discovery(session, query)
                if current != admission.model_copy(update={"query": query}):
                    raise PersonalRuntimeUnavailable("Personal discovery became stale")
                return await load_saved_personal_runtime_target(session, self._cipher, current.binding)
            query = admission.command.query.model_copy(update={"now": now})
            command = admission.command.model_copy(update={"query": query})
            current_tool = await self._prepare_tool(session, command)
            if current_tool != admission.model_copy(update={"command": command}):
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            return await load_saved_personal_runtime_target(session, self._cipher, current_tool.binding)

    async def save_observation(self, command: SavePersonalToolObservation, clock: Callable[[], datetime]) -> None:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                query = command.query.model_copy(update={"now": clock()})
                binding = await load_personal_runtime_binding(session, self._cipher, query)
                await require_personal_runtime_grant_usable(session, self._cipher, query, binding)
                revision = await self._inventory_revision(session, query)
                if binding != command.binding or revision != command.expected_inventory_revision:
                    raise PersonalRuntimeUnavailable("Personal discovery became stale")
                if command.expires_at > binding.expires_at or command.expires_at <= query.now:
                    raise PersonalRuntimeUnavailable("Invalid personal observation")
                observation = PersonalToolObservation(version=3, key=binding.key, authorization_revision=binding.authorization_revision, configuration_revision=binding.configuration_revision, inventory_revision=str(uuid4()), tools=command.tools, expires_at=command.expires_at)
                key = PersonalToolObservationRecordKey(namespace=binding.key.principal.namespace, subject=binding.key.principal.subject, connector_id=binding.key.connector_id)
                await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=PersonalToolObservationRecord(**key.model_dump(), document=self._cipher.encrypt(observation.model_dump_json()))))
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", binding.key.connector_id))
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError, ConnectorConfigurationDecryptionError, ValidationError):
            unavailable = PersonalRuntimeUnavailable("Personal inventory unavailable")
        else:
            return
        raise unavailable from None

    async def _recognizes_revision(
        self, session: DatabaseSession, binding: PersonalRuntimeBinding, observation: PersonalToolObservation
    ) -> bool:
        if observation.configuration_revision != binding.configuration_revision:
            return False
        if observation.authorization_revision == binding.authorization_revision:
            return observation.expires_at <= binding.expires_at
        key = binding.key
        row = await session.find_one(PERSONAL_DISCOVERY_TABLE, _query(discovery_filter(key)))
        if row is None or (row.namespace, row.subject, row.connector_id) != (key.principal.namespace, key.principal.subject, key.connector_id):
            return False
        state = DISCOVERY_AVAILABILITY_ADAPTER.validate_json(self._cipher.decrypt(row.document))
        return (
            isinstance(state, AvailableDiscovery)
            and state.key == key
            and state.endpoint_url == binding.endpoint_url
            and state.configuration_revision == binding.configuration_revision
            and state.authorization_revision == binding.authorization_revision
            and state.expected_authorization_revision == observation.authorization_revision
        )

    async def _prepare_tool(
        self, session: DatabaseSession, command: AdmitPersonalTool
    ) -> PersonalToolAdmission:
        identity = command.identity
        query = command.query
        if identity.connector_kind != "downstream_mcp" or identity.capability_kind != "tool" or identity.connector_id != query.key.connector_id:
            raise PersonalRuntimeUnavailable("Personal tool unavailable")
        try:
            binding = await load_personal_runtime_binding(session, self._cipher, query)
            observation = await self._observation(session, query)
            if observation is None or observation.inventory_revision != command.inventory_revision:
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            if not await self._recognizes_revision(session, binding, observation):
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            for tool in observation.tools:
                if tool.identity.downstream_name == identity.capability_key and contract_fingerprint(tool) == command.fingerprint:
                    await require_personal_runtime_grant_usable(session, self._cipher, query, binding)
                    if observation.authorization_revision != binding.authorization_revision or observation.expires_at <= query.now:
                        raise PersonalInventoryRefreshRequired()
                    return PersonalToolAdmission(command=command, binding=binding, tool=tool)
        except (PersonalAuthorizationRequired, PersonalInventoryRefreshRequired):
            raise
        except Exception:
            raise PersonalRuntimeUnavailable("Personal tool unavailable") from None
        raise PersonalRuntimeUnavailable("Personal tool unavailable")

    async def admit(self, command: AdmitPersonalTool) -> PersonalToolAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._prepare_tool(session, command)
