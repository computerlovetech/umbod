from uuid import UUID, uuid4

from umbod.core.identity.portable import portable_permission_id
from umbod.core.messaging.discovery_events import connector_discovery_changed_event
from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import (
    AllFields,
    Database,
    DatabaseSession,
    Equals,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .ports import ManagedCatalogUnavailable
from .readiness_ports import PortableReadinessMissing, SavedConfigurationGeneration, SavedPortableReadiness
from .schema import (
    CONFIGURATION_CONNECTOR_ID,
    CONFIGURATION_REJECTION_CONNECTOR_ID,
    MANAGED_CONFIGURATION_KEY_PROJECTION,
    MANAGED_CONFIGURATION_REJECTION_TABLE,
    MANAGED_CONFIGURATION_TABLE,
    MANAGED_READINESS_KEY_PROJECTION,
    MANAGED_READINESS_TABLE,
    READINESS_CONNECTOR_ID,
    READINESS_READY,
    ManagedConfigurationRejectionRow,
    ManagedConfigurationRow,
    ManagedReadinessKey,
    ManagedReadinessRow,
)


class DatabaseManagedPortableReadinessStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def is_ready(self, connector_id: UUID) -> bool:
        try:
            async with self._database.read_session() as session:
                return await self.is_ready_in_session(session, connector_id)
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def is_ready_in_session(self, session: ReadSession, connector_id: UUID) -> bool:
        state = await _read_state(session, connector_id)
        return state is not None and state.ready and await _configuration_exists(session, connector_id)

    async def read_status(self, connector_id: UUID) -> SavedPortableReadiness:
        try:
            async with self._database.read_session() as session:
                if not await _configuration_exists(session, connector_id):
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
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def list_ready_connector_ids(self) -> frozenset[UUID]:
        try:
            async with self._database.read_session() as session:
                rows = await session.find_many(
                    MANAGED_READINESS_TABLE,
                    Query(Equals(READINESS_READY, True), MANAGED_READINESS_KEY_PROJECTION, Unordered()),
                )
                return frozenset(UUID(row.connector_id) for row in rows)
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def begin_configuration_check(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                configuration = await _read_configuration(session, connector_id)
                if configuration is None:
                    return PortableReadinessMissing.NOT_READY
                previous = await _read_state(session, connector_id)
                state = await _new_generation(session, connector_id)
                if previous is not None and previous.ready:
                    await emit_discovery_change(session, connector_id)
                return _snapshot(state, configuration)
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_configuration_generation(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        try:
            async with self._database.read_session() as session:
                configuration = await _read_configuration(session, connector_id)
                if configuration is None:
                    return PortableReadinessMissing.NOT_READY
                state = await _read_state(session, connector_id)
                if state is not None:
                    return _snapshot(state, configuration)
            return await self._initialize_legacy_generation(connector_id)
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def _initialize_legacy_generation(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            configuration = await _read_configuration(session, connector_id)
            if configuration is None:
                return PortableReadinessMissing.NOT_READY
            state = await _read_state(session, connector_id)
            if state is None:
                state = await _new_generation(session, connector_id)
            return _snapshot(state, configuration)

    async def read_ready_configuration(
        self, connector_id: UUID,
    ) -> SavedConfigurationGeneration | PortableReadinessMissing:
        try:
            async with self._database.read_session() as session:
                state = await _read_state(session, connector_id)
                if state is None or not state.ready:
                    return PortableReadinessMissing.NOT_READY
                configuration = await _read_configuration(session, connector_id)
                if configuration is None:
                    return PortableReadinessMissing.NOT_READY
                return _snapshot(state, configuration)
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def record_ready(self, connector_id: UUID, checked_generation: UUID) -> bool:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                state = await _read_state(session, connector_id)
                if state is None or UUID(state.generation) != checked_generation:
                    return False
                if not await _configuration_exists(session, connector_id):
                    return False
                if not state.ready:
                    await _write_state(session, connector_id, checked_generation, ready=True)
                    await emit_discovery_change(session, connector_id)
                return True
        except Exception:
            raise ManagedCatalogUnavailable() from None


    async def record_rejected(self, connector_id: UUID, checked_generation: UUID) -> None:
        try:
            async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                state = await _read_state(session, connector_id)
                if state is None or state.ready or state.generation != str(checked_generation):
                    return
                key = ManagedReadinessKey(connector_id=str(connector_id))
                rejection = ManagedConfigurationRejectionRow(connector_id=key.connector_id, generation=state.generation)
                await session.upsert(MANAGED_CONFIGURATION_REJECTION_TABLE, UpsertCommand(key=key, row=rejection))
        except Exception:
            raise ManagedCatalogUnavailable() from None


async def replace_configuration_generation(session: DatabaseSession, connector_id: UUID) -> None:
    await _new_generation(session, connector_id)
    await emit_discovery_change(session, connector_id)


async def install_ready_generation(session: DatabaseSession, connector_id: UUID) -> None:
    await _write_state(session, connector_id, uuid4(), ready=True)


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


async def _configuration_exists(session: ReadSession, connector_id: UUID) -> bool:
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


def _snapshot(state: ManagedReadinessRow, configuration: ManagedConfigurationRow) -> SavedConfigurationGeneration:
    return SavedConfigurationGeneration(UUID(state.generation), dict(configuration.configuration.root))


async def emit_discovery_change(session: DatabaseSession, connector_id: UUID) -> None:
    await append_event_in_session(session, connector_discovery_changed_event("portable", portable_permission_id(connector_id)))
