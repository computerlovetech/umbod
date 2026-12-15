from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_dependencies import get_personal_oauth_service
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import PersonalOAuthPolicy, get_personal_oauth_policy
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_routes import router as oauth_router
from umbod.rest.connectors.downstream_mcp.personal_connections.refresh_dependencies import get_personal_refresh_service
from umbod.rest.connectors.downstream_mcp.personal_connections.refresh_routes import router as refresh_router


@pytest.fixture
def oauth_contract_routes() -> ASGIApp:
    app = FastAPI(openapi_url=None)
    app.include_router(oauth_router, prefix="/api/me")
    app.include_router(refresh_router, prefix="/api/me")

    def enabled_policy() -> PersonalOAuthPolicy:
        return PersonalOAuthPolicy(enabled=True)

    def unexpected_service() -> None:
        pytest.fail("Invalid OAuth requests must be rejected before service resolution")

    def refresh_service(request: Request) -> PersonalRefreshService:
        return request.state.refresh_service

    app.dependency_overrides[get_personal_oauth_policy] = enabled_policy
    app.dependency_overrides[get_personal_oauth_service] = unexpected_service
    app.dependency_overrides[get_personal_refresh_service] = refresh_service
    return app


@pytest.fixture
def oauth_contract_client(oauth_contract_routes: ASGIApp) -> Iterator[TestClient]:
    with TestClient(oauth_contract_routes) as client:
        yield client
