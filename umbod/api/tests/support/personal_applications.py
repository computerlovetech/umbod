from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware import Middleware

from umbod.config import AppConfig
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import create_disabled_analytics_runtime
from umbod.logging import create_application_failure_signal
from umbod.rest.authentication.authorization import JwtVerifier
from umbod.rest.authentication.csrf_middleware import RestCookieCsrfMiddleware
from umbod.rest.authentication.middleware import JwtVerifierFactory, SuppliedJwtVerifierFactory
from umbod.rest.authentication.rest_middleware import RestAuthenticationMiddleware
from umbod.rest.factories import ConnectorApiDependencyFactories, LifespanRootApiAppFactory
from umbod.rest.filesystem.app import FilesystemRestAppFactory
from umbod.rest.filesystem.runtime import FilesystemRestRuntime
from umbod.rest.main import _mount_personal_app


def personal_application(settings: AppConfig, runtime: PersistenceRuntime, verifier: JwtVerifier) -> FastAPI:
    settings.validate_rest_authentication()
    analytics = create_disabled_analytics_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    filesystem = FilesystemRestAppFactory(FilesystemRestRuntime(settings, runtime))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[dict[str, object]]:
        try:
            await runtime.readiness.ensure_ready()
            yield {}
        finally:
            try:
                await analytics.shutdown()
            finally:
                await runtime.shutdown()

    root = LifespanRootApiAppFactory(settings, lifespan).create()
    _mount_personal_app(
        root, settings, factories, analytics,
        create_application_failure_signal(), filesystem,
    )
    filesystem.mount_transfer(root)
    root.user_middleware.extend([
        Middleware(
            RestCookieCsrfMiddleware,
            site_base_url=settings.endpoints.site_base_url,
            allowed_origins=settings.cors.origins,
        ),
        Middleware(
            RestAuthenticationMiddleware, settings=settings,
            admin_verifier_factory=JwtVerifierFactory(),
            user_verifier_factory=SuppliedJwtVerifierFactory(verifier),
        ),
    ])
    return root
