from unittest.mock import AsyncMock

import pytest

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.downstream_mcp_aggregates import command, database_harness
from tests.umbod.core.connectors.downstream_mcp.management.test_setup_update import updater
from umbod.core.connectors.downstream_mcp.setup.inspection import DownstreamSnapshot, inspect_downstream_setup


@pytest.mark.asyncio
@pytest.mark.parametrize("display_name", ["Alpha", "Renamed Alpha"])
async def test_metadata_patch_does_not_probe_downstream(display_name: str) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        harness = await database_harness(runtime.database, lambda _phase: None)
        initial = command()
        await harness.unit_of_work.create(initial)
        probe = AsyncMock()
        probe.probe.side_effect = AssertionError("Unexpected discovery")
        updated = await updater(harness.unit_of_work, probe).update_metadata("alpha", {"display_name": display_name})
        assert updated == initial.definition.model_copy(update={"display_name": display_name})
        snapshot = await inspect_downstream_setup(runtime.database, "alpha")
        assert isinstance(snapshot, DownstreamSnapshot)
        assert snapshot.definition == updated
        probe.probe.assert_not_awaited()
    finally:
        await runtime.shutdown()
