from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime, prepared_inmemory_runtime
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from tests.umbod.rest.user_catalogue.query_budget_support import CountingRuntime, QueryCounts
from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app, create_app_with_dependency_factories


@pytest.fixture
def admin_permission_http(
) -> Iterator[AdminPermissionHttp]:
    settings = AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "simulation", "environment": "local", "simulated_admin": True,
        },
        personal_connections={"enabled": False},
    )
    root = create_app(settings)
    app = next(
        route.app for route in root.routes
        if isinstance(route, Mount) and route.path == "/api/admin"
    )
    with TestClient(root) as client:
        runtime = client.portal.call(prepared_inmemory_runtime)
        counts = QueryCounts()
        wrapped_runtime = CountingRuntime(runtime, counts)
        factories = ConnectorApiDependencyFactories.from_settings(settings, wrapped_runtime)

        def permission_factories() -> ConnectorApiDependencyFactories:
            return factories

        app.dependency_overrides[get_connector_api_dependency_factories] = permission_factories
        try:
            yield client, app, factories, counts
        finally:
            app.dependency_overrides.clear()
            client.portal.call(wrapped_runtime.shutdown)


class TestDeploymentVerifier:
    __test__ = False

    def verify(self, token: str) -> JwtClaims:
        if token not in {"test-grant-administrator", "member"}:
            raise JwtVerificationError("Unexpected credential")
        groups = ["umbod-admins"] if token == "test-grant-administrator" else ["member"]
        return JwtClaims(claims={"iss": "https://identity.example/", "sub": token, "groups": groups})


@pytest.fixture
def grant_runtime() -> PersistenceRuntime:
    return create_inmemory_runtime()


@pytest.fixture
def grant_client(
    grant_runtime: PersistenceRuntime,
    request: pytest.FixtureRequest,
) -> Iterator[TestClient]:
    config = AppConfig(
        runtime={"profile": "production", "auth": "auth0"},
        mcp={"tool_exposure_default_mode": "code_mode"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "jwt",
            "environment": "production",
            "jwks_url": "https://identity.example/jwks",
        },
        oidc={"issuer_url": "https://identity.example/", "audience": "umbod-api"},
    )
    runtime = grant_runtime
    if getattr(request, "param", "verified") == "local":
        config = AppConfig(
            runtime={"profile": "local", "auth": "simulation"},
            rest={"metrics_enabled": False},
            connector_store={"type": "inmemory"},
            admin_authentication={"mode": "simulation", "simulated_admin": True},
        )
        factories = ConnectorApiDependencyFactories.from_settings(
            config, runtime
        )
        app = create_app_with_dependency_factories(factories)
    else:
        factories = ConnectorApiDependencyFactories.from_settings(
            config, runtime
        )
        app = create_app_with_dependency_factories(
            factories, admin_verifier=TestDeploymentVerifier()
        )
    with TestClient(app) as client:
        yield client



@pytest.fixture
def group_commands() -> dict[str, dict[str, JsonValue]]:
    return {
        "connector-grants": {
            "operation": "patch_connectors", "connectors": [{"connector_id": "test", "permission_status": "enabled"}],
        },
        "skill-grants": {
            "operation": "grant", "action": "use",
            "resource": {"kind": "skill", "source_id": str(uuid4()), "name": "review"},
        },
        "filesystem-grants": {
            "operation": "set_namespace_access", "expected_revision": 1, "access": "read",
            "resource": {"kind": "filesystem_namespace", "namespace_id": str(uuid4())},
        },
        "tool-exposure": {"provider_key": "internal:filesystem", "expected_revision": 0, "mode": "deferred"},
    }
