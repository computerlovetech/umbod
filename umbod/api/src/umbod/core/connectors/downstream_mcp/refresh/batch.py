import asyncio
from collections.abc import Awaitable, Callable


async def refresh_connectors[Outcome](
    connector_ids: tuple[str, ...],
    refresh_connector: Callable[[str], Awaitable[Outcome]],
    maximum_concurrency: int,
) -> dict[str, Outcome]:
    if maximum_concurrency <= 0:
        raise ValueError("maximum concurrency must be positive")

    pending = iter(connector_ids)
    outcomes: dict[str, Outcome] = {}

    async def work() -> None:
        for connector_id in pending:
            outcomes[connector_id] = await refresh_connector(connector_id)

    async with asyncio.TaskGroup() as workers:
        for _ in range(min(maximum_concurrency, len(connector_ids))):
            workers.create_task(work())
    return outcomes
