from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from umbod.core.activity.collection import ArchiveMode, CollectionQuery, ReceiptBucket
from umbod.core.activity.ports import CollectionReader
from umbod.core.activity.service import CollectionService
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER, AuthenticationProvenance, CallerContext
from umbod.core.personal_access_tokens import UntrustedPersonalAccessTokenCaller
from umbod.core.personal_access_tokens.ports import PersonalAccessTokenOwnerResolver
from umbod.core.telemetry.analytics import TelemetryAnalyticsUnavailable, analytics_owner_id
from umbod.core.telemetry.reporting import OwnerScope
from umbod.rest.authentication.deps import ADMIN_AUTHORIZED_STATE_KEY, get_caller_context
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.personal_access_tokens.deps import get_personal_access_token_owner_resolver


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


def read_all_owned() -> bool:
    return False


def require_activity_admin(request: Request) -> bool:
    if getattr(request.state, ADMIN_AUTHORIZED_STATE_KEY, False) is not True:
        raise HTTPException(status_code=403, detail="Forbidden")
    return True


def get_activity_scope(
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    owner_resolver: Annotated[
        PersonalAccessTokenOwnerResolver, Depends(get_personal_access_token_owner_resolver)
    ],
    all_owned: Annotated[bool, Depends(read_all_owned)],
) -> OwnerScope:
    try:
        owner = owner_resolver.resolve(caller)
    except UntrustedPersonalAccessTokenCaller:
        raise HTTPException(status_code=403, detail="Verified identity required") from None
    if owner.issuer == LOCAL_DEVELOPMENT_ISSUER and caller.authentication != AuthenticationProvenance.LOCAL_SIMULATION:
        raise HTTPException(status_code=403, detail="Verified identity required")
    return OwnerScope(owner_id=analytics_owner_id(owner.issuer, owner.subject), all_owned=all_owned)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_activity_clock() -> Callable[[], datetime]:
    return _utc_now


def get_collection_service(
    reader: Annotated[CollectionReader, Depends(get_collection_reader)],
    clock: Annotated[Callable[[], datetime], Depends(get_activity_clock)],
) -> CollectionService:
    return CollectionService(reader, clock)
