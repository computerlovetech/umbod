import asyncio

import pytest

from umbod.core.connectors.downstream_mcp.refresh import RefreshSucceeded, refresh_connectors


@pytest.mark.asyncio
@pytest.mark.parametrize("maximum_concurrency", [1, 2])
async def test_configured_batch_processes_all_ids_with_a_fixed_worker_budget(maximum_concurrency: int) -> None:
    connector_ids = tuple(f"connector-{index}" for index in range(10))
    workers_ready = asyncio.Event()
    release = asyncio.Event()
    worker_tasks: set[asyncio.Task[object]] = set()
    started: list[str] = []

    async def refresh_connector(connector_id: str) -> RefreshSucceeded:
        task = asyncio.current_task()
        assert task is not None
        worker_tasks.add(task)
        started.append(connector_id)
        if len(started) == maximum_concurrency:
            workers_ready.set()
        await release.wait()
        return RefreshSucceeded()

    batch = asyncio.create_task(refresh_connectors(
        connector_ids, refresh_connector, maximum_concurrency,
    ))
    try:
        await asyncio.wait_for(workers_ready.wait(), timeout=1)
        assert started == list(connector_ids[:maximum_concurrency])
    finally:
        release.set()
        outcomes = await batch

    assert outcomes == dict.fromkeys(connector_ids, RefreshSucceeded())
    assert len(worker_tasks) == maximum_concurrency
