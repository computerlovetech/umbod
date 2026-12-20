from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter

from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries, DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.setup import ReprepareDownstreamSetup
from umbod.core.connectors.native.setup import NativePending
from umbod.core.connectors.proposals import ProposalKind, resolve_proposal_kind
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.system_settings.dependencies import SystemSettingsAccess

from .configuration import SubmissionRoute
from .downstream_mcp import setup_routes as downstream
from .downstream_mcp.dependencies import get_downstream_connector_queries, get_downstream_connector_updater
from .downstream_mcp.errors import setup_conflict
from .downstream_mcp.setup_approval import (
    UpdateApproval, approve_downstream_update, reprepare_downstream_update,
)
from .native import setup_routes as native
from .portable import setup_routes as portable
from .portable.dependencies import PortableAdministrationFactory
from .portable.setup_dependencies import (
    PortableSetupAccess, parse_setup_id, require_empty_body, require_portable_setup_access, require_setup_access,
)
from .portable.setup_errors import setup_not_found, setup_unavailable
from .portable.setup_models import SetupApproval, SetupResponse

PROPOSALS_PREFIX = "/connector-proposals"
router = APIRouter(
    prefix=PROPOSALS_PREFIX, tags=["connector proposals"], route_class=SubmissionRoute,
    dependencies=[Depends(require_setup_access)],
)
ProposalId = Annotated[UUID, Depends(parse_setup_id)]
Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]
Review = native.Review | downstream.Review | SetupResponse
Approval = native.NativeApproval | UpdateApproval | SetupApproval


async def get_proposal_kind(identifier: ProposalId, factories: Factories) -> ProposalKind:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
        kind = await resolve_proposal_kind(runtime.database, identifier)
    except (OSError, PersistenceStartupError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
        raise setup_unavailable() from None
    if kind == "not_found":
        raise setup_not_found()
    return kind


async def require_proposal_access(
    kind: Annotated[ProposalKind, Depends(get_proposal_kind)], settings: SystemSettingsAccess,
) -> ProposalKind:
    if kind == "portable":
        await require_portable_setup_access(settings)
    return kind


AuthorizedKind = Annotated[ProposalKind, Depends(require_proposal_access)]


@router.get("/{setup_id}")
async def review_proposal(
    identifier: ProposalId, kind: AuthorizedKind, native_setup: native.SetupAccess,
    downstream_setup: downstream.SetupAccess, portable_setup: PortableSetupAccess, cipher: native.ConfigurationCipher,
) -> Review:
    if kind == "native":
        return native.review(await native_setup.browser_review(identifier, cipher))
    if kind == "downstream_mcp":
        return downstream.review(await downstream_setup.browser_review(identifier))
    return portable.review(await portable_setup.status_by_id(identifier))


PortableApproval = Callable[[], Awaitable[SetupResponse]]


def get_portable_approval(
    identifier: ProposalId, request: Request, setup: PortableSetupAccess, administration: PortableAdministrationFactory,
) -> PortableApproval:
    async def approve() -> SetupResponse:
        return await portable.approve_portable_setup(identifier, request, setup, await administration())

    return approve


@router.post("/{setup_id}/reprepare", openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "$id": "urn:umbod:connector-proposal-reprepare", **ReprepareDownstreamSetup.model_json_schema(),
    }}}},
})
async def reprepare_proposal(
    identifier: ProposalId, kind: AuthorizedKind, request: Request, downstream_setup: downstream.SetupAccess,
) -> downstream.PendingUpdate:
    if kind != "downstream_mcp":
        raise setup_conflict()
    return await reprepare_downstream_update(identifier, request, downstream_setup)


@router.post("/{setup_id}/approve", openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "$id": "urn:umbod:connector-proposal-approval", **TypeAdapter(Approval).json_schema(),
    }}}},
})
async def approve_proposal(
    identifier: ProposalId, kind: AuthorizedKind, request: Request,
    native_setup: native.SetupAccess, downstream_setup: downstream.SetupAccess, cipher: native.ConfigurationCipher,
    queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)],
    updater: Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)],
    approve_portable: Annotated[PortableApproval, Depends(get_portable_approval)],
) -> Review:
    if kind == "native":
        return await native.approve_native_setup(identifier, request, native_setup, cipher)
    if kind == "downstream_mcp":
        return await approve_downstream_update(identifier, request, downstream_setup, queries, updater)
    return await approve_portable()


@router.post("/{setup_id}/cancel")
async def cancel_proposal(
    identifier: ProposalId, kind: AuthorizedKind, request: Request, native_setup: native.SetupAccess,
    downstream_setup: downstream.SetupAccess, portable_setup: PortableSetupAccess,
) -> Review:
    await require_empty_body(request)
    if kind == "native":
        cancelled = await native_setup.cancel(identifier)
        if isinstance(cancelled, NativePending):
            raise setup_unavailable()
        return native.review(cancelled)
    if kind == "downstream_mcp":
        return downstream.review(await downstream_setup.cancel(identifier))
    return portable.review(await portable_setup.cancel(identifier))
