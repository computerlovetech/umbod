from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .evidence import read_authored_description, read_tool_inventory, runtime_inventory_tools
from .http_authentication import PortableHttpAuthenticationType
from .pinned_source import EffectivePortablePin, find_effective_pin_metadata, find_managed_connector
from .ports import ManagedCatalogUnavailable
from .readiness_ports import PortableReadinessMissing, SavedConfigurationGeneration, SavedPortableReadiness
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    CONFIGURATION_GENERATION_CONNECTOR,
    CONFIGURATION_GENERATIONS,
    CONFIGURATION_REJECTION_CONNECTOR_ID,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID,
    ConfigurationGeneration,
    ManagedConfigurationKey,
    ManagedConfigurationRejectionRow,
    ManagedConfigurationRow,
    ManagedConnectorRow,
    ManagedReadinessKey,
    ManagedReadinessRow,
    ManagedValues,
)


class DatabaseManagedPortableReadinessStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    @asynccontextmanager
    async def _read_session(self) -> AsyncIterator[ReadSession]:
        try:
            async with self._database.read_session() as session:
                yield session
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None

    async def is_ready(self, connector_id: UUID) -> bool:
        async with self._read_session() as session:
            return await self.is_ready_in_session(session, connector_id)

    async def is_ready_in_session(self, session: ReadSession, connector_id: UUID) -> bool:
        state = await _read_state(session, connector_id)
        return (
            state is not None and state.ready
            and await configuration_exists(session, connector_id)
            and await _has_runtime_evidence(session, connector_id)
        )

    async def has_authored_description(self, connector_id: UUID) -> bool:
        async with self._read_session() as session:
            return await read_authored_description(session, str(connector_id)) is not None

    async def read_status(self, connector_id: UUID) -> SavedPortableReadiness:
        async with self._read_session() as session:
            if not await configuration_exists(session, connector_id):
                return "not_configured"
            state = await _read_state(session, connector_id)
            if state is None:
                return "unchecked"
            if state.ready:
                return "ready"
            rejected = await session.find_one(
                MANAGED_CONFIGURATION_REJECTION_TABLE,
                Query(Equals(CONFIGURATION_REJECTION_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
            )
            return "rejected" if rejected is not None and rejected.generation == state.generation else "unchecked"

    async def begin_configuration_check(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                configuration = await _read_configuration(session, connector_id)
                if configuration is None or not await _has_runtime_evidence(session, connector_id):
                    return PortableReadinessMissing.NOT_READY
                previous = await _read_state(session, connector_id)
                state = await _new_generation(session, connector_id)
                if previous is not None and previous.ready:
                    await emit_discovery_change(session, connector_id)
                return _snapshot(state, configuration)
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = ManagedCatalogUnavailable()
        raise failure from None

    async def read_ready_configuration(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        async with self._read_session() as session:
            state = await _read_state(session, connector_id)
            if state is None or not state.ready:
                return PortableReadinessMissing.NOT_READY
            configuration = await _read_configuration(session, connector_id)
            if configuration is None:
                return PortableReadinessMissing.NOT_READY
            return _snapshot(state, configuration)

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                state = await _read_state(session, connector_id)
                if state is None or _decode_generation(state) != checked_generation:
                    return False
                if not await configuration_exists(session, connector_id) or not await _has_runtime_evidence(session, connector_id):
                    return False
                if not state.ready:
                    await _write_state(session, connector_id, checked_generation, ready=True)
                    await emit_discovery_change(session, connector_id)
                return True
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = ManagedCatalogUnavailable()
        raise failure from None

    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                state = await _read_state(session, connector_id)
                if state is None or state.ready or state.generation != str(checked_generation):
                    return
                key = ManagedReadinessKey(connector_id=str(connector_id))
                rejection = ManagedConfigurationRejectionRow(connector_id=key.connector_id, generation=state.generation)
                await session.upsert(MANAGED_CONFIGURATION_REJECTION_TABLE, UpsertCommand(key=key, row=rejection))
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            failure = ManagedCatalogUnavailable()
        else:
            return
        raise failure from None


async def _has_runtime_evidence(session: ReadSession, connector_id: UUID) -> bool:
    connector = await find_managed_connector(session, connector_id)
    if not isinstance(connector, ManagedConnectorRow):
        return False
    pin = await find_effective_pin_metadata(session, connector)
    if not isinstance(pin, EffectivePortablePin):
        return False
    inventory = await read_tool_inventory(session, connector.connector_id)
    return (
        bool(runtime_inventory_tools(inventory))
        and await read_authored_description(session, connector.connector_id) is not None
    )


async def replace_configuration_generation(session: DatabaseSession, connector_id: UUID) -> str:
    state = await _new_generation(session, connector_id)
    await _record_configuration_write(session, connector_id, state.generation)
    return state.generation


async def configuration_generation(session: ReadSession, connector_id: UUID) -> str:
    row = await session.find_one(CONFIGURATION_GENERATIONS, Query(
        Equals(CONFIGURATION_GENERATION_CONNECTOR, str(connector_id)), AllFields(), Unordered(),
    ))
    return row.generation if row else "initial"


async def _record_configuration_write(session: DatabaseSession, connector_id: UUID, generation: str) -> None:
    await session.upsert(CONFIGURATION_GENERATIONS, UpsertCommand(
        key=ManagedConfigurationKey(connector_id=str(connector_id)),
        row=ConfigurationGeneration(connector_id=str(connector_id), generation=generation),
    ))
    await emit_discovery_change(session, connector_id)


async def configuration_values(session: ReadSession, connector_id: UUID) -> dict[str, str]:
    row = await _read_configuration(session, connector_id)
    return dict(row.configuration.root) if row else {}


async def install_checked_configuration(session: DatabaseSession, connector_id: UUID, values: dict[str, str]) -> UUID:
    await session.upsert(MANAGED_CONFIGURATION_TABLE, UpsertCommand(
        key=ManagedConfigurationKey(connector_id=str(connector_id)),
        row=ManagedConfigurationRow(connector_id=str(connector_id), configuration=ManagedValues(values)),
    ))
    generation = await install_ready_generation(session, connector_id)
    await _record_configuration_write(session, connector_id, str(generation))
    return generation


async def install_ready_generation(session: DatabaseSession, connector_id: UUID) -> UUID:
    generation = uuid4()
    await _write_state(session, connector_id, generation, ready=True)
    return generation


async def _new_generation(session: DatabaseSession, connector_id: UUID) -> ManagedReadinessRow:
    return await _write_state(session, connector_id, uuid4(), ready=False)


async def _write_state(
    session: DatabaseSession, connector_id: UUID, generation: UUID, *, ready: bool,
) -> ManagedReadinessRow:
    key = ManagedReadinessKey(connector_id=str(connector_id))
    row = ManagedReadinessRow(connector_id=key.connector_id, generation=str(generation), ready=ready)
    await session.upsert(MANAGED_READINESS_TABLE, UpsertCommand(key=key, row=row))
    return row


async def _read_state(session: ReadSession, connector_id: UUID) -> ManagedReadinessRow | None:
    return await session.find_one(
        MANAGED_READINESS_TABLE, Query(Equals(READINESS_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )


async def configuration_exists(session: ReadSession, connector_id: UUID) -> bool:
    configuration = await session.find_one(
        MANAGED_CONFIGURATION_TABLE,
        Query(Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)), MANAGED_CONFIGURATION_KEY_PROJECTION, Unordered()),
    )
    return configuration is not None


async def _read_configuration(session: ReadSession, connector_id: UUID) -> ManagedConfigurationRow | None:
    return await session.find_one(
        MANAGED_CONFIGURATION_TABLE,
        Query(Equals(CONFIGURATION_CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )


def _decode_generation(state: ManagedReadinessRow) -> UUID:
    try:
        return UUID(state.generation)
    except ValueError as error:
        raise PersistenceDecodingError(MANAGED_READINESS_TABLE.name, "generation", error) from error


def _snapshot(state: ManagedReadinessRow, configuration: ManagedConfigurationRow) -> SavedConfigurationGeneration:
    return SavedConfigurationGeneration(_decode_generation(state), dict(configuration.configuration.root))


async def emit_discovery_change(session: DatabaseSession, connector_id: UUID) -> None:
    await emit_provider_change(session, connector_id, providers=(), revoked=())


async def emit_provider_change(
    session: DatabaseSession, connector_id: UUID, *,
    providers: Iterable[tuple[str, PortableHttpAuthenticationType]], revoked: tuple[str, ...],
) -> None:
    event = connector_discovery_changed_event("portable", portable_permission_id(connector_id))
    event.metadata.update({f"http_provider.{target}": provider for target, provider in providers})
    event.metadata.update({f"http_provider.{target}": "removed" for target in revoked})
    await append_event_in_session(session, event)
