from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from tests.umbod.rest.user_catalogue.query_budget_support import CountingRuntime, QueryCounts
from umbod.config import AppConfig, PermissionsConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories

ISSUER = "https://identity.example.com/"


@pytest.fixture
def user_http(monkeypatch: pytest.MonkeyPatch) -> Iterator[AdminPermissionHttp]:
    with user_app(monkeypatch, create_inmemory_runtime(), PermissionsConfig()) as http:
        yield http


@contextmanager
def user_app(
    monkeypatch: pytest.MonkeyPatch, persistence: PersistenceRuntime, permissions: PermissionsConfig,
) -> Iterator[AdminPermissionHttp]:
    def verify(self: ProductionJwksJwtVerifier, token: str) -> JwtClaims:
        return JwtClaims(claims={
            "iss": "wrong" if token == "foreign" else self.issuer,
            "sub": token, "admins": [] if token == "ordinary" else ["admin"],
        })

    monkeypatch.setattr(ProductionJwksJwtVerifier, "verify", verify)
    settings = AppConfig(
        permissions=permissions,
        runtime={"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False}, connector_store={"type": "inmemory"},
        connector_security={"configuration_secret": "grant-user-secret"},
        admin_authentication={
            "mode": "jwt", "environment": "production", "jwks_url": ISSUER + "jwks",
            "membership_claim": "admins", "required_membership": "admin",
        },
        oidc={"issuer_url": ISSUER, "audience": "umbod-api", "client_id": "web-client"},
    )
    counts = QueryCounts()
    runtime = CountingRuntime(persistence, counts)
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime)
    root = create_app_with_dependency_factories(factories)
    admin = next(route.app for route in root.routes if isinstance(route, Mount) and route.path == "/api/admin")
    with TestClient(root, headers={"Authorization": "Bearer reader"}) as client:
        yield client, admin, factories, counts
