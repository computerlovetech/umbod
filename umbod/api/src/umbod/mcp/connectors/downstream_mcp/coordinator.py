from collections.abc import Callable
from dataclasses import dataclass

from umbod.core.activation import ActivationStore
from umbod.core.capabilities.tools.names import PublicToolIdentitySource
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUnitOfWork
from umbod.core.connectors.downstream_mcp.probe import DownstreamDiscovery
from umbod.core.connectors.downstream_mcp.refresh import ConnectorRefreshJob
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionReader, ToolCatalogStore
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.signals import SignalPublisher

from .capability_notifications import (
    CapabilityListChangeNotifier,
    NativeCapabilityChangeMonitor,
    NativeCapabilityProjection,
)
from .catalog_reconciliation import NotifyingDiscoveryCommitter
from .discovery_execution import (
    BoundedConnectorDiscoveryRefresher,
    ConfiguredConnectorRefresher,
)
from .discovery_persistence import PeriodicDiscoveryOperations
from .discovery_scheduling import (
    ConnectorDiscoverySchedule,
    ConnectorDiscoveryScheduleOptions,
    PeriodicDiscoveryRunner,
)


@dataclass(frozen=True)
class DownstreamDiscoveryCoordinatorOptions:
    refresh_interval_seconds: float
    maximum_concurrency: int
    jitter_ratio: float
    maximum_backoff_seconds: float

    def __post_init__(self) -> None:
        if self.refresh_interval_seconds <= 0:
            raise ValueError("refresh interval must be positive")
        if self.maximum_concurrency <= 0:
            raise ValueError("maximum concurrency must be positive")
        if not 0 <= self.jitter_ratio <= 1:
            raise ValueError("jitter ratio must be between zero and one")
        if self.maximum_backoff_seconds < self.refresh_interval_seconds:
            raise ValueError("maximum backoff must not be less than refresh interval")


@dataclass(frozen=True)
class DownstreamDiscoveryStores:
    definitions: ConnectorDefinitionReader
    catalogs: ToolCatalogStore
    activations: ActivationStore
    publishing: ConnectorPublishingStore
    unit_of_work: DownstreamConnectorUnitOfWork


@dataclass(frozen=True)
class DownstreamDiscoveryAdapters:
    discovery: DownstreamDiscovery
    notifier: CapabilityListChangeNotifier
    native_capabilities: NativeCapabilityProjection
    monotonic_clock: Callable[[], float]
    random_source: Callable[[], float]
    identity_source: PublicToolIdentitySource
    application_failures: SignalPublisher[ApplicationFailure]


@dataclass(frozen=True)
class DownstreamDiscoveryComponents:
    runner: PeriodicDiscoveryRunner
    configured_refresher: ConfiguredConnectorRefresher
    connector_refresher: BoundedConnectorDiscoveryRefresher
    native_monitor: NativeCapabilityChangeMonitor


class DownstreamDiscoveryCoordinator:
    def __init__(self, components: DownstreamDiscoveryComponents) -> None:
        self._components = components

    async def run(self) -> None:
        await self._components.runner.run()

    def stop(self) -> None:
        self._components.runner.stop()

    async def refresh_configured_connectors(self, force: bool) -> None:
        await self._components.configured_refresher.refresh(force)

    async def refresh_connector(self, connector_id: str) -> None:
        await self._components.connector_refresher.refresh(connector_id, force=True)

    def forget_connector(self, connector_id: str) -> None:
        self._components.connector_refresher.forget(connector_id)

    async def initialize_native_capabilities(self) -> None:
        await self._components.native_monitor.initialize()

    async def reconcile_native_capabilities(self) -> None:
        await self._components.native_monitor.reconcile()


def create_downstream_discovery_coordinator(
    stores: DownstreamDiscoveryStores,
    adapters: DownstreamDiscoveryAdapters,
    options: DownstreamDiscoveryCoordinatorOptions,
) -> DownstreamDiscoveryCoordinator:
    schedule = _create_schedule(adapters, options)
    native_monitor = NativeCapabilityChangeMonitor(adapters.native_capabilities, adapters.notifier)
    committer = NotifyingDiscoveryCommitter(
        stores.unit_of_work, stores.catalogs, stores.activations, stores.publishing, native_monitor,
    )
    job = ConnectorRefreshJob(adapters.discovery, stores.unit_of_work, committer, adapters.identity_source)
    connector_refresher = BoundedConnectorDiscoveryRefresher(
        job, schedule, options.maximum_concurrency, adapters.application_failures,
    )
    configured_refresher = ConfiguredConnectorRefresher(
        stores.definitions, connector_refresher, options.maximum_concurrency,
    )
    periodic_operations = PeriodicDiscoveryOperations(configured_refresher)
    runner = PeriodicDiscoveryRunner(
        options.refresh_interval_seconds,
        periodic_operations.list_connector_ids,
        periodic_operations.refresh_listed,
        adapters.application_failures,
    )
    return DownstreamDiscoveryCoordinator(
        DownstreamDiscoveryComponents(
            runner, configured_refresher, connector_refresher, native_monitor
        )
    )


def _create_schedule(
    adapters: DownstreamDiscoveryAdapters,
    options: DownstreamDiscoveryCoordinatorOptions,
) -> ConnectorDiscoverySchedule:
    return ConnectorDiscoverySchedule(
        ConnectorDiscoveryScheduleOptions(
            options.refresh_interval_seconds,
            options.jitter_ratio,
            options.maximum_backoff_seconds,
        ),
        adapters.monotonic_clock,
        adapters.random_source,
    )
