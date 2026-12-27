from uuid import UUID

from umbod.core.connectors.proposals import resolve_proposal_kind
from umbod.core.messaging import DatabaseEventCheckpointStore
from umbod.core.persistence import Database
from umbod.infrastructure.persistence.schema_preparation import APPLICATION_PERSISTENCE_TABLES


_SETUP_ID = UUID("3690e353-3597-41e7-9c4a-98baf3dad358")
HISTORICAL_ROWS = {
    "connector_configuration_generations": ("retired", "c32f4288-48cf-45e8-8730-b4c607407761"),
    "connector_configurations": ("retired", "opaque", "2026-02-03T04:05:06+00:00"),
    "native_connector_setups": (str(_SETUP_ID), "f507ec56-ba37-46bd-9abe-9c5e17f95491", 4102444800, "{}"),
}
REOPEN_ROWS = {
    **HISTORICAL_ROWS,
    "mcp_group_connector_permissions": ("orphan", "retired"),
    "messaging_checkpoints": ("unrelated", 37),
}


async def assert_reopened_state(database: Database) -> None:
    assert HISTORICAL_ROWS.keys().isdisjoint(table.name for table in APPLICATION_PERSISTENCE_TABLES)
    assert await resolve_proposal_kind(database, _SETUP_ID) == "not_found"
    assert await DatabaseEventCheckpointStore(database).get_last_processed_sequence("unrelated") == 37
