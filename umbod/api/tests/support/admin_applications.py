from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.connectors.native.registry import ConnectorRegistration
from umbod.logging import create_application_failure_signal
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_diagnostics import install_oauth_diagnostics
from umbod.rest.connectors.icons import install_icon_diagnostics
from umbod.rest.connectors.portable.diagnostics import install_portable_diagnostics
from umbod.rest.authentication import (
    AdminAuthenticationMiddleware, AdminAuthenticationStrategyFactory, AdminAuthorizationServiceFactory, JwtVerifierFactory,
)
from umbod.rest.authentication.csrf_middleware import RestCookieCsrfMiddleware
from umbod.rest.authentication.rest_middleware import RestAuthenticationMiddleware
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.factories import ConnectorApiDependencyFactories, LifespanRootApiAppFactory
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.settings import APISettings


@asynccontextmanager
async def admin_runtime(
    settings: APISettings, *, registrations: Sequence[ConnectorRegistration] = (),
) -> AsyncIterator[dict[str, object]]:
    persistence = create_inmemory_runtime()
    try:
        await persistence.readiness.ensure_ready()
        factories = ConnectorApiDependencyFactories.from_settings(settings, persistence, registrations)
        yield {DEPENDENCY_FACTORIES_STATE_KEY: factories}
    finally:
        await persistence.shutdown()


def admin_application(
    admin: FastAPI, settings: APISettings, *,
    mount_path: str = "/api/admin",
    runtime: Callable[[APISettings], AbstractAsyncContextManager[dict[str, object]]] = admin_runtime,
) -> FastAPI:
    def lifespan(_app: FastAPI) -> AbstractAsyncContextManager[dict[str, object]]:
        return runtime(settings)

    def configuration() -> APISettings:
        return settings

    admin.dependency_overrides.setdefault(get_app_config, configuration)
    failures = create_application_failure_signal()
    install_icon_diagnostics(admin, failures)
    install_portable_diagnostics(admin, failures)
    install_oauth_diagnostics(admin, failures)
    app = LifespanRootApiAppFactory(settings, lifespan).create()
    app.mount(mount_path, admin)
    verifier = JwtVerifierFactory()
    strategy = AdminAuthenticationStrategyFactory(AdminAuthorizationServiceFactory(verifier)).create(settings)
    app.add_middleware(AdminAuthenticationMiddleware, strategy=strategy)
    app.add_middleware(
        RestAuthenticationMiddleware, settings=settings, admin_verifier_factory=verifier, user_verifier_factory=verifier,
    )
    app.add_middleware(
        RestCookieCsrfMiddleware, site_base_url=settings.endpoints.site_base_url, allowed_origins=settings.cors.origins,
    )
    return app
