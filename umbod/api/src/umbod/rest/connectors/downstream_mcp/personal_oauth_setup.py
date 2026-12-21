from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ConfigDict, Field

from umbod.proxies import Model
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionOverrideStore
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory import configured_personal_oauth_setup_provider
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import (
    AvailableOutcome, PersonalOAuthAdministration, PersonalOAuthSetupInitializationFailed, RefreshRequired, SetupOutcome,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationQuery, PersonalOAuthConfigurationUnavailable,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import (
    PersonalOAuthSetupConflict,
    PersonalOAuthSetupProvider,
    PersonalOAuthSetupQuery,
    PersonalOAuthSetupService,
    PersonalOAuthSetupStatus,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthConfigurationResponse, PersonalOAuthSnapshot
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_setup import setup_clock
from umbod.rest.connectors.dependencies import get_connector_capability_description_override_store
from .dependencies import Factories, get_downstream_stores, get_downstream_connector_queries, get_public_mcp_base_url
from .personal_connections.oauth_dependencies import get_personal_callback_policy, require_personal_oauth
from .personal_connections.oauth_diagnostics import get_setup_failure_observer
from .personal_connections.oauth_policy import OAuthPolicy
from .presentation import connector_response
from .schemas import ConnectorResponse


class AvailablePersonalOAuthOverview(Model):
    connector: ConnectorResponse
    policy: PersonalOAuthConfigurationResponse
    setup: PersonalOAuthSetupStatus
    outcome: AvailableOutcome


class UnavailablePersonalOAuthOverview(Model):
    connector: ConnectorResponse
    policy: PersonalOAuthConfigurationResponse
    setup: None
    outcome: Literal["unavailable"]


PersonalOAuthOverview = AvailablePersonalOAuthOverview | UnavailablePersonalOAuthOverview
SaveResult = PersonalOAuthOverview | RefreshRequired
SetupProviderFactory = Callable[[], AbstractAsyncContextManager[PersonalOAuthSetupProvider]]


class SetupRequest(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: str = Field(min_length=1, max_length=128)


class SetupValidationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def bounded_handler(request: Request) -> Response:
            if request.method == "POST":
                chunks: list[bytes] = []
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 2048:
                        return JSONResponse(status_code=413, content={"detail": {"code": "invalid_personal_oauth_setup"}})
                    chunks.append(chunk)
                request._body = b"".join(chunks)
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={"detail": {"code": "invalid_personal_oauth_setup"}})

        return bounded_handler


def get_setup_provider(factories: Factories) -> SetupProviderFactory:
    def open_provider() -> AbstractAsyncContextManager[PersonalOAuthSetupProvider]:
        return configured_personal_oauth_setup_provider(
            get_personal_callback_policy(factories), require_public_ip=factories.settings.mcp.require_public_ip,
        )

    return open_provider


def get_administration(
    factories: Factories,
    policy: OAuthPolicy,
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
    provider: Annotated[SetupProviderFactory, Depends(get_setup_provider)],
    failures: Annotated[PersonalOAuthFailureObserver, Depends(get_setup_failure_observer)],
    queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)],
    public_mcp_base_url: Annotated[str, Depends(get_public_mcp_base_url)],
    overrides: Annotated[ConnectorCapabilityDescriptionOverrideStore, Depends(get_connector_capability_description_override_store)],
) -> PersonalOAuthAdministration[PersonalOAuthOverview]:
    @asynccontextmanager
    async def service() -> AsyncIterator[PersonalOAuthSetupService]:
        async with provider() as opened:
            yield PersonalOAuthSetupService(stores.personal_oauth_setup, opened, failures, setup_clock)

    def query(connector_id: str) -> PersonalOAuthSetupQuery | PersonalOAuthConfigurationQuery:
        if not policy.enabled:
            return PersonalOAuthConfigurationQuery(connector_id=connector_id)
        return PersonalOAuthSetupQuery(
            connector_id=connector_id,
            redirect_uri=factories.settings.endpoints.api_base_url.rstrip("/") + "/api/oauth/downstream-mcp/callback",
        )

    async def present(snapshot: PersonalOAuthSnapshot, outcome: SetupOutcome) -> PersonalOAuthOverview:
        connector = await connector_response(queries, snapshot.definition, public_mcp_base_url, overrides)
        if outcome == "unavailable":
            return UnavailablePersonalOAuthOverview(connector=connector, policy=snapshot.policy, setup=None, outcome=outcome)
        return AvailablePersonalOAuthOverview(connector=connector, policy=snapshot.policy, setup=snapshot.setup, outcome=outcome)

    return PersonalOAuthAdministration(stores.personal_oauth_setup, service, failures, query, present)


Administration = Annotated[PersonalOAuthAdministration[PersonalOAuthOverview], Depends(get_administration)]
router = APIRouter(route_class=SetupValidationRoute, dependencies=[Depends(require_personal_oauth)])


@router.post("/{connector_id}/personal-oauth/check", response_model=PersonalOAuthOverview)
async def check_setup(connector_id: str, request: SetupRequest, administration: Administration) -> PersonalOAuthOverview:
    try:
        return await administration.check(connector_id, request.expected_revision)
    except PersonalOAuthConfigurationUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_oauth_setup_unavailable"}) from None
    except PersonalOAuthSetupConflict:
        raise HTTPException(status_code=409, detail={"code": "personal_oauth_setup_conflict"}) from None
    except PersonalOAuthSetupInitializationFailed:
        raise HTTPException(status_code=500, detail={"code": "personal_oauth_setup_failed"}) from None
