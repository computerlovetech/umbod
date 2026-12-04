import asyncio

from umbod.core.connectors.downstream_mcp.refresh import (
    ConnectorRefreshJob,
    RefreshFailed,
    RefreshObsoleteFailure,
    RefreshRejected,
    RefreshSucceeded,
    refresh_connectors,
)
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionReader
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.diagnostics.discovery import downstream_discovery_failure
from umbod.core.signals import SignalPublisher

from .discovery_scheduling import ConnectorDiscoverySchedule


class BoundedConnectorDiscoveryRefresher:
    def __init__(
        self,
        job: ConnectorRefreshJob,
        schedule: ConnectorDiscoverySchedule,
        maximum_concurrency: int,
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._job = job
        self._schedule = schedule
        self._semaphore = asyncio.Semaphore(maximum_concurrency)
        self._application_failures = application_failures
        self._locks: dict[str, asyncio.Lock] = {}

    async def refresh(self, connector_id: str, force: bool) -> None:
        if not force and not self._schedule.is_due(connector_id, self._schedule.now()):
            return
        lock = self._locks.setdefault(connector_id, asyncio.Lock())
        if lock.locked():
            return
        async with lock, self._semaphore:
            started_at = self._schedule.now()
            if not force and not self._schedule.is_due(connector_id, started_at):
                return
            result = await self._job.refresh_connector(connector_id)
            if isinstance(result, (RefreshFailed, RefreshObsoleteFailure, RefreshRejected)):
                elapsed_ms = int((self._schedule.now() - started_at) * 1000)
                failures = self._schedule.record_failure(connector_id)
                self._application_failures.send(downstream_discovery_failure(
                    connector_id, result.diagnostic.reason, result.diagnostic.evidence,
                    failures, elapsed_ms,
                ))
            elif isinstance(result, RefreshSucceeded):
                self._schedule.record_success(connector_id)

    def forget(self, connector_id: str) -> None:
        lock = self._locks.get(connector_id)
        if lock is not None and lock.locked():
            return
        self._locks.pop(connector_id, None)
        self._schedule.forget(connector_id)

    def connector_ids(self) -> set[str]:
        return set(self._locks)


class ConfiguredConnectorRefresher:
    def __init__(
        self,
        definitions: ConnectorDefinitionReader,
        connector_refresher: BoundedConnectorDiscoveryRefresher,
        maximum_concurrency: int,
    ) -> None:
        self._definitions = definitions
        self._connector_refresher = connector_refresher
        self._maximum_concurrency = maximum_concurrency

    async def refresh(self, force: bool) -> None:
        await self.refresh_listed(await self.list_connector_ids(), force)

    async def list_connector_ids(self) -> tuple[str, ...]:
        return tuple(
            definition.connector_id for definition in (await self._definitions.list()).definitions
        )

    async def refresh_listed(self, connector_ids: tuple[str, ...], force: bool) -> None:
        for stale_connector_id in self._connector_refresher.connector_ids() - set(connector_ids):
            self._connector_refresher.forget(stale_connector_id)

        async def refresh_connector(connector_id: str) -> None:
            await self._connector_refresher.refresh(connector_id, force)

        await refresh_connectors(
            connector_ids, refresh_connector, self._maximum_concurrency,
        )
