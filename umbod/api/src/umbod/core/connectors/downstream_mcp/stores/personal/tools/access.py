from collections.abc import Callable
from datetime import datetime
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.activation.stores import get_status_in_session
from umbod.core.permissions.stores.reads import group_ids_filter
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_CONNECTOR_ID,
    CAPABILITY_PERMISSION_KEY,
    CAPABILITY_PERMISSION_KIND,
    CAPABILITY_PERMISSION_TABLE,
)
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

from ....personal.connections import PersonalConnectionKey
from ....personal.tools import (
    AdmitPersonalTool,
    MissingInventoryRevision,
    PersonalAuthorizationRequired,
    PersonalDiscoveryAdmission,
    PersonalInventoryRefreshRequired,
    PersonalInventoryRevision,
    PersonalRuntimeAuthorizationQuery,
    PersonalRuntimeBinding,
    PersonalRuntimeUnavailable,
    PersonalToolAdmission,
    PersonalToolObservation,
    PresentInventoryRevision,
    SavePersonalToolObservation,
    contract_fingerprint,
)
from ....personal.oauth.refresh import PersonalRefreshSuccessor
from ....personal.tools.runtime_models import RenewedInventoryPending
from ..oauth.refresh_records import RefreshedInventory, load_refresh_record, save_refresh
from ..runtime.binding_policy import PersonalAuthorizationBindingPolicy, ProjectedPersonalBinding
from .catalogue import save_catalogue_entries
from .policies import load_personal_tool_policy
from ..runtime.connector_admission import bind_admitted_personal_connector
from ...queries import query_all as _query
from .schema import (
    PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID,
    PERSONAL_TOOL_OBSERVATION_NAMESPACE,
    PERSONAL_TOOL_OBSERVATION_SUBJECT,
    PERSONAL_TOOL_OBSERVATION_TABLE,
    PersonalToolObservationRecord,
    PersonalToolObservationRecordKey,
)

_OBSERVATION_DOCUMENT_ADAPTER = TypeAdapter(dict[str, object])


async def _require_active_granted_contract(session: DatabaseSession, command: AdmitPersonalTool) -> None:
    identity = command.identity
    ref = CapabilityRef("downstream_mcp", identity.connector_id, "tool", identity.capability_key)
    if await get_status_in_session(session, ref) != ActivationStatus.ENABLED:
        raise PersonalRuntimeUnavailable("Personal tool unavailable")
    if not command.query.group_ids:
        raise PersonalRuntimeUnavailable("Personal tool unavailable")
    grant = await session.find_one(CAPABILITY_PERMISSION_TABLE, _query(AllOf((
        Equals(CAPABILITY_PERMISSION_CONNECTOR_ID, identity.connector_id),
        Equals(CAPABILITY_PERMISSION_KIND, "tool"),
        Equals(CAPABILITY_PERMISSION_KEY, identity.capability_key),
        group_ids_filter(command.query.group_ids),
    ))))
    if grant is None:
        raise PersonalRuntimeUnavailable("Personal tool unavailable")
    policy = await load_personal_tool_policy(session, identity.connector_id)
    if not any(
        tool.identity.downstream_name == identity.capability_key and contract_fingerprint(tool) == command.fingerprint
        for tool in policy.tools
    ):
        raise PersonalRuntimeUnavailable("Personal tool unavailable")


class EncryptedPersonalToolAccessStore:
    def __init__(self, database: Database, cipher: TextCipher, binding_policy: PersonalAuthorizationBindingPolicy) -> None:
        self._database = database
        self._cipher = cipher
        self._binding_policy = binding_policy

    async def _observation(self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery) -> PersonalToolObservation | MissingInventoryRevision:
        row = await session.find_one(PERSONAL_TOOL_OBSERVATION_TABLE, _query(AllOf((Equals(PERSONAL_TOOL_OBSERVATION_CONNECTOR_ID, query.key.connector_id), Equals(PERSONAL_TOOL_OBSERVATION_NAMESPACE, query.key.principal.namespace), Equals(PERSONAL_TOOL_OBSERVATION_SUBJECT, query.key.principal.subject)))))
        if row is None:
            return MissingInventoryRevision(kind="missing")
        if (row.namespace, row.subject, row.connector_id) != (query.key.principal.namespace, query.key.principal.subject, query.key.connector_id):
            raise PersonalRuntimeUnavailable("Personal inventory unavailable")
        document = _OBSERVATION_DOCUMENT_ADAPTER.validate_json(self._cipher.decrypt(row.document))
        if PersonalConnectionKey.model_validate(document.get("key")) != query.key:
            raise PersonalRuntimeUnavailable("Personal inventory unavailable")
        try:
            return PersonalToolObservation.model_validate(document)
        except ValidationError:
            return MissingInventoryRevision(kind="missing")

    @staticmethod
    def _inventory_revision(observation: PersonalToolObservation | MissingInventoryRevision) -> PersonalInventoryRevision:
        if isinstance(observation, MissingInventoryRevision):
            return observation
        return PresentInventoryRevision(kind="present", revision=observation.inventory_revision)

    async def _prepare_discovery(
        self, session: DatabaseSession, query: PersonalRuntimeAuthorizationQuery
    ) -> PersonalDiscoveryAdmission:
        binding = await bind_admitted_personal_connector(session, query, self._binding_policy)
        await self._binding_policy.require_usable(session, query, binding)
        try:
            revision = self._inventory_revision(await self._observation(session, query))
        except Exception:
            raise PersonalRuntimeUnavailable("Personal inventory unavailable") from None
        return PersonalDiscoveryAdmission(query=query, binding=binding, inventory_revision=revision)

    async def admit_discovery(self, query: PersonalRuntimeAuthorizationQuery) -> PersonalDiscoveryAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._prepare_discovery(session, query)

    async def revalidate(
        self, session: DatabaseSession, admission: PersonalDiscoveryAdmission | PersonalToolAdmission, now: datetime,
    ) -> PersonalRuntimeBinding:
        if isinstance(admission, PersonalDiscoveryAdmission):
            query = admission.query.model_copy(update={"now": now})
            current = await self._prepare_discovery(session, query)
            if current != admission.model_copy(update={"query": query}):
                raise PersonalRuntimeUnavailable("Personal discovery became stale")
            return current.binding
        query = admission.command.query.model_copy(update={"now": now})
        command = admission.command.model_copy(update={"query": query})
        current_tool = await self._prepare_tool(session, command)
        if current_tool.command.inventory_revision != command.inventory_revision:
            raise RenewedInventoryPending(current_tool.binding.authorization_revision)
        if current_tool != admission.model_copy(update={"command": command}):
            raise PersonalRuntimeUnavailable("Personal tool unavailable")
        return current_tool.binding

    async def save_observation(self, command: SavePersonalToolObservation, clock: Callable[[], datetime]) -> None:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                query = command.query.model_copy(update={"now": clock()})
                binding = await bind_admitted_personal_connector(session, query, self._binding_policy)
                await self._binding_policy.require_usable(session, query, binding)
                previous = await self._observation(session, query)
                revision = self._inventory_revision(previous)
                if binding != command.binding:
                    raise PersonalRuntimeUnavailable("Personal discovery became stale")
                if revision != command.expected_inventory_revision:
                    raise PersonalInventoryRefreshRequired()
                if command.expires_at > binding.inventory_expires_at or command.expires_at <= query.now:
                    raise PersonalRuntimeUnavailable("Invalid personal observation")
                observation = PersonalToolObservation(version=3, key=binding.key, authorization_revision=binding.authorization_revision, configuration_revision=binding.configuration_revision, inventory_revision=str(uuid4()), tools=command.tools, expires_at=command.expires_at)
                if isinstance(previous, PersonalToolObservation) and previous.authorization_revision != binding.authorization_revision:
                    record = await load_refresh_record(session, self._cipher, binding.key)
                    if isinstance(record, PersonalRefreshSuccessor) and record.previous_revision == previous.authorization_revision and record.revision == binding.authorization_revision:
                        await save_refresh(session, self._cipher, RefreshedInventory(
                            key=binding.key, previous_revision=record.previous_revision, revision=record.revision,
                            previous_inventory=previous.inventory_revision, inventory=observation.inventory_revision,
                        ))
                key = PersonalToolObservationRecordKey(namespace=binding.key.principal.namespace, subject=binding.key.principal.subject, connector_id=binding.key.connector_id)
                await session.upsert(PERSONAL_TOOL_OBSERVATION_TABLE, UpsertCommand(key=key, row=PersonalToolObservationRecord(**key.model_dump(), document=self._cipher.encrypt(observation.model_dump_json()))))
                await save_catalogue_entries(session, self._cipher, observation, binding.endpoint_url, known_keys=set())
                await append_event_in_session(session, connector_discovery_changed_event("downstream_mcp", binding.key.connector_id))
        except (PersistenceBusyError, PersistenceOperationError, PersistenceDecodingError, ConnectorConfigurationDecryptionError, ValidationError):
            unavailable = PersonalRuntimeUnavailable("Personal inventory unavailable")
        else:
            return
        raise unavailable from None

    async def _recognizes_revision(
        self, session: DatabaseSession, binding: PersonalRuntimeBinding, observation: PersonalToolObservation, now: datetime,
    ) -> bool:
        if observation.configuration_revision != binding.configuration_revision:
            return False
        if observation.authorization_revision == binding.authorization_revision:
            return observation.expires_at <= binding.inventory_expires_at
        state = await self._binding_policy.read_projected_binding(session, binding.key, now)
        return (
            isinstance(state, ProjectedPersonalBinding)
            and state.key == binding.key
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
            binding = await bind_admitted_personal_connector(session, query, self._binding_policy)
            await _require_active_granted_contract(session, command)
            observation = await self._observation(session, query)
            if isinstance(observation, MissingInventoryRevision):
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            if observation.inventory_revision != command.inventory_revision:
                record = await load_refresh_record(session, self._cipher, binding.key)
                if not (
                    isinstance(record, RefreshedInventory) and record.revision == binding.authorization_revision
                    and record.previous_inventory == command.inventory_revision and record.inventory == observation.inventory_revision
                ):
                    raise PersonalRuntimeUnavailable("Personal tool unavailable")
                command = command.model_copy(update={"inventory_revision": observation.inventory_revision})
            if not await self._recognizes_revision(session, binding, observation, query.now):
                raise PersonalRuntimeUnavailable("Personal tool unavailable")
            for tool in observation.tools:
                if tool.identity.downstream_name == identity.capability_key and contract_fingerprint(tool) == command.fingerprint:
                    await self._binding_policy.require_usable(session, query, binding)
                    if observation.authorization_revision != binding.authorization_revision:
                        record = await load_refresh_record(session, self._cipher, binding.key)
                        if isinstance(record, PersonalRefreshSuccessor) and record.previous_revision == observation.authorization_revision and record.revision == binding.authorization_revision:
                            raise RenewedInventoryPending(binding.authorization_revision)
                        raise PersonalInventoryRefreshRequired()
                    if observation.expires_at <= query.now:
                        raise PersonalInventoryRefreshRequired()
                    return PersonalToolAdmission(command=command, binding=binding, tool=tool)
        except (PersonalAuthorizationRequired, PersonalInventoryRefreshRequired, RenewedInventoryPending):
            raise
        except Exception:
            raise PersonalRuntimeUnavailable("Personal tool unavailable") from None
        raise PersonalRuntimeUnavailable("Personal tool unavailable")

    async def readmit(self, command: AdmitPersonalTool, authorization_revision: str) -> PersonalToolAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            observation = await self._observation(session, command.query)
            if isinstance(observation, MissingInventoryRevision) or observation.authorization_revision != authorization_revision:
                await _require_active_granted_contract(session, command)
                raise PersonalInventoryRefreshRequired()
            current = command.model_copy(update={"inventory_revision": observation.inventory_revision})
            admission = await self._prepare_tool(session, current)
            if admission.binding.authorization_revision != authorization_revision:
                raise PersonalRuntimeUnavailable("Personal authorization changed")
            return admission

    async def admit(self, command: AdmitPersonalTool) -> PersonalToolAdmission:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self._prepare_tool(session, command)
