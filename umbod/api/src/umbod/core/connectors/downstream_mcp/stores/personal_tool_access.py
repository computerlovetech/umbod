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
    PersonalInventoryRefreshRequired,
    PersonalInventoryRevision,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeTarget,
    PersonalRuntimeUnavailable,
    PersonalToolAdmission,
    PersonalToolObservation,
    PersonalToolRecord,
    PresentInventoryRevision,
    SavePersonalToolObservation,
    contract_fingerprint,
)
from .personal_authorization_rejections import record_rejection
from .personal_runtime_authorizations import load_personal_runtime_binding, load_personal_runtime_target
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
from .ports import CONNECTOR_DEFINITION_ADAPTER
from .schema import CONNECTOR_DEFINITION_CONNECTOR_ID, CONNECTOR_DEFINITION_TABLE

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

    async def read_inventory_revision(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalInventoryRevision:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            try:
                await load_personal_runtime_target(session, self._cipher, query)
                return await self._inventory_revision(session, query)
            except PersonalAuthorizationRequired:
                raise
            except Exception:
                raise PersonalRuntimeUnavailable("Personal inventory unavailable") from None

    async def save_observation(self, command: SavePersonalToolObservation) -> None:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                target = await load_personal_runtime_target(session, self._cipher, command.query)
                revision = await self._inventory_revision(session, command.query)
                if target != command.target or revision != command.expected_inventory_revision:
                    raise PersonalRuntimeUnavailable("Personal discovery became stale")
                if command.expires_at > target.expires_at or command.expires_at <= command.query.now:
                    raise PersonalRuntimeUnavailable("Invalid personal observation")
                observation = PersonalToolObservation(version=3, key=target.key, authorization_revision=target.authorization_revision, configuration_revision=target.configuration_revision, inventory_revision=str(uuid4()), tools=command.tools, expires_at=command.expires_at)
                key = PersonalToolObservationRecordKey(namespace=target.key.principal.namespace, subject=target.key.principal.subject, connector_id=target.key.connector_id)
                await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=PersonalToolObservationRecord(**key.model_dump(), document=self._cipher.encrypt(observation.model_dump_json()))))
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", target.key.connector_id))
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError, ConnectorConfigurationDecryptionError, ValidationError):
            unavailable = PersonalRuntimeUnavailable("Personal inventory unavailable")
        else:
            return
        raise unavailable from None

    async def _available(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery, target: PersonalRuntimeTarget, *, require_fresh_observation: bool) -> tuple[PersonalToolRecord, ...]:
        observation = await self._observation(session, query)
        if observation is None:
            return ()
        if observation.authorization_revision != target.authorization_revision:
            if require_fresh_observation:
                return ()
            row = await session.find_one(PERSONAL_DISCOVERY_TABLE, _query(discovery_filter(query.key)))
            if row is None or (row.namespace, row.subject, row.connector_id) != (query.key.principal.namespace, query.key.principal.subject, query.key.connector_id):
                return ()
            state = DISCOVERY_AVAILABILITY_ADAPTER.validate_json(self._cipher.decrypt(row.document))
            if not isinstance(state, AvailableDiscovery) or state.key != query.key or state.endpoint_url != target.endpoint_url or state.configuration_revision != target.configuration_revision or state.authorization_revision != target.authorization_revision or state.expected_authorization_revision != observation.authorization_revision:
                return ()
        if (
            observation.configuration_revision != target.configuration_revision
            or require_fresh_observation and observation.expires_at <= query.now
            or observation.authorization_revision == target.authorization_revision and observation.expires_at > target.expires_at
        ):
            return ()
        definition_row = await session.find_one(CONNECTOR_DEFINITION_TABLE, _query(Equals(CONNECTOR_DEFINITION_CONNECTOR_ID, query.key.connector_id)))
        if definition_row is None:
            return ()
        definition = CONNECTOR_DEFINITION_ADAPTER.validate_python(definition_row.document)
        return tuple(
            PersonalToolRecord(definition=definition, tool=tool, inventory_revision=observation.inventory_revision, fingerprint=contract_fingerprint(tool))
            for tool in observation.tools
        )

    async def admit(self, command: AdmitPersonalTool) -> PersonalToolAdmission:
        identity = command.identity
        if identity.connector_kind != "downstream_mcp" or identity.capability_kind != "tool" or identity.connector_id != command.query.key.connector_id:
            raise PersonalRuntimeUnavailable("Personal tool unavailable")
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            try:
                binding = await load_personal_runtime_binding(session, self._cipher, command.query)
                records = await self._available(session, command.query, binding, require_fresh_observation=False)
                for record in records:
                    if record.tool.identity.downstream_name == identity.capability_key and record.inventory_revision == command.inventory_revision and record.fingerprint == command.fingerprint:
                        target = await load_personal_runtime_target(session, self._cipher, command.query)
                        if not await self._available(session, command.query, target, require_fresh_observation=True):
                            raise PersonalInventoryRefreshRequired()
                        return PersonalToolAdmission(target=target, tool=record.tool)
            except (PersonalAuthorizationRequired, PersonalInventoryRefreshRequired):
                raise
            except Exception:
                raise PersonalRuntimeUnavailable("Personal tool unavailable") from None
            raise PersonalRuntimeUnavailable("Personal tool unavailable")
