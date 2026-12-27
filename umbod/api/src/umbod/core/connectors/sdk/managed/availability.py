from uuid import UUID

from umbod.core.persistence import DatabaseSession

from .readiness_store import emit_discovery_change


async def emit_availability_change(session: DatabaseSession, connector_id: UUID) -> None:
    await emit_discovery_change(session, connector_id)
