from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends

from umbod.core.activity.collection import ArchiveMode, CollectionQuery, ReceiptBucket
from umbod.core.activity.ports import CollectionReader
from umbod.core.activity.service import CollectionService
from umbod.core.telemetry.analytics import OwnedLog, OwnersScope, TelemetryAnalyticsUnavailable
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.telemetry_analytics.routes import get_personal_analytics_scope


class DisabledCollectionReader:
    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]:
        del query
        raise TelemetryAnalyticsUnavailable("Collection is unavailable")


def get_archive_mode(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> ArchiveMode:
    config = factories.settings.telemetry_analytics
    if not config.raw_archive_enabled:
        return "disabled"
    return "all_signals" if config.raw_archive_all_signals else "logs_only"


def get_collection_reader() -> CollectionReader:
    return DisabledCollectionReader()


def get_harness_activity_owner(
    scope: Annotated[OwnersScope, Depends(get_personal_analytics_scope)],
) -> OwnedLog:
    return OwnedLog(kind="owned", owner_id=scope.owner_ids[0])


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_activity_clock() -> Callable[[], datetime]:
    return _utc_now


def get_collection_service(
    reader: Annotated[CollectionReader, Depends(get_collection_reader)],
    clock: Annotated[Callable[[], datetime], Depends(get_activity_clock)],
) -> CollectionService:
    return CollectionService(reader, clock)
