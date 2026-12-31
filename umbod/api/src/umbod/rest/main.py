from umbod.core.connectors.downstream_mcp.stores.personal.tools.catalogue import import_personal_tool_catalogue
from umbod.core.connectors.downstream_mcp.oauth.service import OAuthService
from umbod.rest.connectors.downstream_mcp.oauth import get_oauth_service, router as oauth_router
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast
from time import monotonic
from fastapi import APIRouter, FastAPI, Request, Response
from starlette._utils import get_route_path
from starlette.middleware import Middleware
from starlette.routing import BaseRoute
from umbod.core.persistence import PersistenceRuntime
from umbod.core.telemetry.analytics import TelemetryAnalyticsRuntime
from umbod.infrastructure import create_configured_analytics_runtime
from umbod.rest.authentication import (
    AdminAuthenticationDebugMiddleware,
    AdminAuthenticationMiddleware,
    AdminAuthenticationStrategyFactory,
    AdminAuthorizationServiceFactory,
    JwtVerifierFactory,
)
from umbod.rest.authentication.authorization import JwtVerifier
from umbod.rest.authentication.middleware import SuppliedJwtVerifierFactory
from umbod.config.identity_policy import IdentitySource, application_identities
from umbod.core.group_grants.registry import GrantTargetRegistry, IdentityRegistrations
from umbod.rest.mcp_permissions.dependencies import get_target_registry
from umbod.rest.authentication.rest_middleware import RestAuthenticationMiddleware
from umbod.rest.agent_behaviour import personal_router as personal_agent_behaviour_router
from umbod.rest.agent_behaviour import router as agent_behaviour_router
from umbod.rest.activity import (
    admin_router as admin_activity_router,
    read_all_owned,
    require_activity_admin,
    router as activity_router,
)
from umbod.rest.admin_overview import router as admin_overview_router
from umbod.rest.user_catalogue import router as user_catalogue_router
from umbod.rest.errors import personal_internal_error
from umbod.rest.filesystem.app import FilesystemRestAppFactory
from umbod.rest.filesystem.runtime import FilesystemRestRuntime
from umbod.rest.connectors.downstream_mcp.personal_connections import router as personal_connections_router
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_callback import (
    PersonalOAuthQueryRedactionMiddleware,
)
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_callback_app import create_personal_oauth_callback_app
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_policy import PersonalOAuthPolicy
from umbod.rest.authentication.csrf_middleware import RestCookieCsrfMiddleware
from umbod.rest.connectors.capabilities import router as capabilities_router
from umbod.rest.connectors.configuration import router as configuration_router
from umbod.rest.connectors.inventory import router as inventory_router
from umbod.rest.connectors.publication_routes import router as publication_router
from umbod.rest.connectors import (
    downstream_mcp_router as downstream_mcp_connector_router,
)
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.factories import (
    ConnectorApiDependencyFactories,
    LifespanRootApiAppFactory,
    SubApiAppFactory,
)
from umbod.rest.instance_configuration import router as instance_configuration_router
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.mcp_permissions import router as mcp_permission_router
from umbod.rest.groups import router as groups_router
from umbod.rest.agent_tokens import router as agent_tokens_router
from umbod.rest.skills import router as skill_sources_router
from umbod.rest.identity_directory.routes import admin_router as identity_directory_admin_router, personal_router as identity_directory_personal_router
from umbod.rest.metrics import (
    AdminRestMetricsMiddleware,
    RestMetricsRecorderExposer,
    RestMetricsServer,
)
from umbod.infrastructure import create_rest_metrics_recorder, create_rest_metrics_http_server
from umbod.config import AppConfig, load_server_app_config
from umbod.logging import create_application_failure_signal, flush_logging
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_diagnostics import install_oauth_diagnostics
from umbod.rest.settings import APISettings
from umbod.rest.install import router as install_router
from umbod.rest.system import router as system_router
from umbod.rest.system_settings.routes import router as system_settings_router
from umbod.rest.connectors.icons import install_icon_diagnostics
from umbod.rest.connectors.sdk import (
    SDK_CONNECTORS_PREFIX,
    router as sdk_connector_router,
)
from umbod.rest.connectors.sdk.diagnostics import install_sdk_diagnostics
from umbod.installed_startup import start_installed_connectors
from umbod.sdk_runtime import open_admin_sdk_runtime
from umbod.rest.action_reviews import router as action_reviews_router
from umbod.rest.connectors.deletion_reviews import router as deletion_reviews_router
from umbod.rest.connectors.proposals import router as proposals_router
from umbod.rest.setup_privacy import SetupPrivacyMiddleware
from umbod.rest.connectors.sdk.setup_routes import router as sdk_setup_router
from umbod.rest.system.routes import health
from umbod.rest.system.schemas import HealthResponse
from umbod.rest.personal_access_tokens import router as personal_access_tokens_router
from umbod.rest.telemetry_setup import router as telemetry_setup_router
from umbod.rest.telemetry_setup.claim_redaction import InstallClaimQueryRedactionMiddleware
from umbod.rest.telemetry_setup.install_claims import personal_router as personal_install_claim_router, public_router as public_install_claim_router
from umbod.rest.telemetry.composition import (
    install_analytics_dependencies,
    install_collection_dependency,
)
from umbod.rest.users import create_user_profile_router
from umbod.rest.users.jwks import (
    CachedSigningKeyResolver,
    DisabledSigningKeyResolver,
    JwksSigningKeySetSource,
)


OAuthDependencyOverrides = Mapping[Callable[..., object], Callable[..., object]]


@dataclass(frozen=True)
class _CreateAppArguments:
    settings: APISettings | None
    admin_verifier: JwtVerifier | None
    oauth_dependencies: OAuthDependencyOverrides
    user_verifier_factory: JwtVerifierFactory
    identities: IdentityRegistrations | IdentitySource


def _create_oauth_dependency_overrides(service: object) -> OAuthDependencyOverrides:
    if service is None:
        return {}

    def provide_oauth_service() -> OAuthService:
        return cast(OAuthService, service)

    return {get_oauth_service: provide_oauth_service}


def _resolve_create_app_arguments(*args: Any, **kwargs: Any) -> _CreateAppArguments:
    if len(args) > 1:
        raise TypeError("create_app() takes from 0 to 1 positional arguments")
    unknown_keywords = set(kwargs) - {"settings", "admin_verifier", "oauth_service", "user_verifier", "identities"}
    if unknown_keywords:
        unknown_keyword = next(iter(unknown_keywords))
        raise TypeError(
            f"create_app() got an unexpected keyword argument '{unknown_keyword}'"
        )
    settings = cast(APISettings | None, args[0] if args else kwargs.get("settings"))
    if args and "settings" in kwargs:
        raise TypeError("create_app() got multiple values for argument 'settings'")
    identities = kwargs.get("identities", IdentitySource.CONFIGURED)
    if "identities" in kwargs and not isinstance(identities, IdentityRegistrations):
        raise TypeError("Expected identity registrations")
    return _CreateAppArguments(
        identities=identities,
        settings=settings,
        admin_verifier=cast(JwtVerifier | None, kwargs.get("admin_verifier")),
        oauth_dependencies=_create_oauth_dependency_overrides(kwargs.get("oauth_service")),
        user_verifier_factory=(
            SuppliedJwtVerifierFactory(cast(JwtVerifier, kwargs["user_verifier"]))
            if kwargs.get("user_verifier") is not None else JwtVerifierFactory()
        ),
    )


def _attach_dependency_factories(
    app: FastAPI, dependency_factories: ConnectorApiDependencyFactories
) -> None:

    @app.middleware("http")
    async def attach_dependency_factories(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        setattr(request.state, DEPENDENCY_FACTORIES_STATE_KEY, dependency_factories)
        return await call_next(request)


def _attach_admin_authorization(app: FastAPI, settings: APISettings, verifier_factory: JwtVerifierFactory) -> None:
    if settings.admin_authentication.mode == "disabled":
        return
    app.add_middleware(
        AdminAuthenticationMiddleware,
        strategy=AdminAuthenticationStrategyFactory(
            AdminAuthorizationServiceFactory(verifier_factory)
        ).create(settings),
    )
    if settings.admin_authentication.debug_enabled:
        app.add_middleware(
            AdminAuthenticationDebugMiddleware,
            jwt_header_name=settings.admin_authentication.jwt_header_name,
            profile_header_name=settings.user_profile.jwt_header_name,
        )


def _mount_admin_app(
    app: FastAPI,
    settings: APISettings,
    dependency_factories: ConnectorApiDependencyFactories,
    app_config: AppConfig,
    verifier_factory: JwtVerifierFactory,
    oauth_dependencies: OAuthDependencyOverrides,
    provide_target_registry: Callable[[], GrantTargetRegistry],
    analytics_runtime: TelemetryAnalyticsRuntime,
    application_failures: SignalPublisher[ApplicationFailure],
    filesystem: FilesystemRestAppFactory,
) -> tuple[BaseRoute, ...]:
    admin_router = APIRouter()
    admin_router.include_router(configuration_router)
    admin_router.include_router(capabilities_router)
    admin_router.include_router(inventory_router)
    admin_router.include_router(publication_router)
    admin_router.include_router(mcp_permission_router, prefix="/permissions")
    admin_router.include_router(groups_router)
    admin_router.include_router(agent_tokens_router)
    admin_router.include_router(skill_sources_router)
    admin_router.include_router(identity_directory_admin_router)
    admin_router.include_router(admin_overview_router)
    admin_router.include_router(agent_behaviour_router)
    admin_router.include_router(admin_activity_router)
    admin_router.include_router(oauth_router)
    admin_router.include_router(deletion_reviews_router)
    admin_router.include_router(action_reviews_router)
    admin_router.include_router(proposals_router)
    admin_router.include_router(sdk_setup_router)
    admin_router.include_router(downstream_mcp_connector_router)
    admin_router.include_router(instance_configuration_router)
    admin_router.include_router(system_settings_router)
    admin_router.include_router(sdk_connector_router)
    filesystem_routes = filesystem.admin_route_descriptions().routes
    admin_app = SubApiAppFactory(
        title="umbod-admin-api", router=admin_router,
    ).create_with_schema_routes(filesystem_routes)
    filesystem.mount_admin(admin_app)
    admin_app.dependency_overrides.update(oauth_dependencies)
    admin_routes = (*admin_router.routes, *filesystem_routes)

    def provide_app_config() -> AppConfig:
        return app_config

    admin_app.dependency_overrides[get_target_registry] = provide_target_registry
    _attach_dependency_factories(admin_app, dependency_factories)
    install_oauth_diagnostics(admin_app, application_failures)
    install_sdk_diagnostics(admin_app, application_failures)
    install_icon_diagnostics(admin_app, application_failures)
    install_analytics_dependencies(admin_app, analytics_runtime)
    install_collection_dependency(admin_app, analytics_runtime)
    admin_app.dependency_overrides[read_all_owned] = require_activity_admin
    admin_app.dependency_overrides[get_app_config] = provide_app_config
    _attach_admin_authorization(admin_app, settings, verifier_factory)
    @admin_app.middleware("http")
    async def prevent_policy_response_caching(
        request: Request, call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        sdk_path = f"/api/admin{SDK_CONNECTORS_PREFIX}"
        if (
            request.url.path.startswith("/api/admin/activity/")
            or get_route_path(request.scope).startswith("/permissions/")
            or get_route_path(request.scope).startswith("/connectors/inventory")
            or (
                get_route_path(request.scope).startswith("/connectors/")
                and get_route_path(request.scope).endswith((
                    "/capabilities", "/publish", "/unpublish", "/configuration", "/configuration/validations",
                ))
            )
            or request.url.path == sdk_path
            or request.url.path.startswith(f"{sdk_path}/")
            or "/agent-behaviour" in request.url.path
            or "/personal-oauth" in request.url.path
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/api/admin", admin_app)
    return admin_routes


def _mount_personal_app(
    app: FastAPI,
    settings: APISettings,
    dependency_factories: ConnectorApiDependencyFactories,
    analytics_runtime: TelemetryAnalyticsRuntime,
    application_failures: SignalPublisher[ApplicationFailure],
    filesystem: FilesystemRestAppFactory,
    provide_target_registry: Callable[[], GrantTargetRegistry],
) -> None:
    user_router = APIRouter()
    user_router.include_router(create_user_profile_router())
    user_router.include_router(user_catalogue_router)
    user_router.include_router(activity_router)
    user_router.include_router(personal_agent_behaviour_router)
    user_router.include_router(identity_directory_personal_router)
    user_router.include_router(personal_access_tokens_router)
    user_router.include_router(telemetry_setup_router)
    user_router.include_router(personal_install_claim_router)
    if settings.personal_connections.enabled:
        user_router.include_router(personal_connections_router)
    personal_app = SubApiAppFactory(
        title="umbod-personal-api", router=user_router,
    ).create_with_schema_routes(filesystem.personal_route_descriptions().routes)
    personal_app.dependency_overrides[get_target_registry] = provide_target_registry
    filesystem.mount_personal(personal_app, dependency_factories.group_membership_source, provide_target_registry)
    personal_app.add_exception_handler(Exception, personal_internal_error)

    _attach_dependency_factories(personal_app, dependency_factories)
    install_analytics_dependencies(personal_app, analytics_runtime)
    install_collection_dependency(personal_app, analytics_runtime)
    install_oauth_diagnostics(personal_app, application_failures)

    def provide_app_config() -> AppConfig:
        return settings

    personal_app.dependency_overrides[get_app_config] = provide_app_config
    @personal_app.middleware("http")
    async def prevent_user_response_caching(
        request: Request, call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/api/me", personal_app)


def _mount_personal_oauth_callback_app(
    app: FastAPI,
    settings: APISettings,
    dependency_factories: ConnectorApiDependencyFactories,
    application_failures: SignalPublisher[ApplicationFailure],
) -> None:
    if not (settings.personal_connections.enabled and settings.personal_connections.oauth_enabled):
        return
    callback_app = create_personal_oauth_callback_app(
        dependency_factories, PersonalOAuthPolicy(enabled=True), application_failures,
    )
    app.mount("/api/oauth/downstream-mcp", callback_app)


def _mount_system_app(
    app: FastAPI, dependency_factories: ConnectorApiDependencyFactories
) -> None:
    system_app = SubApiAppFactory(
        title="umbod-system-api", router=system_router
    ).create()
    _attach_dependency_factories(system_app, dependency_factories)
    app.mount("/system", system_app)
    app.add_api_route(
        "/api/system/health", health, response_model=HealthResponse, methods=["GET"]
    )


def _create_configured_lifespan(
    metrics_server: RestMetricsServer,
    factories: ConnectorApiDependencyFactories,
    settings: APISettings,
    metrics_enabled: bool,
    analytics_runtime: TelemetryAnalyticsRuntime,
    manage_analytics: bool,
    manage_persistence: bool,
) -> Callable[[FastAPI], AbstractAsyncContextManager[dict[str, object]]]:

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[dict[str, object]]:
        persistence_runtime = factories.persistence_runtime
        resolver = (
            CachedSigningKeyResolver(
                JwksSigningKeySetSource(
                    settings.admin_authentication.jwks_url, timeout_seconds=3.0
                ),
                monotonic,
                ttl_seconds=300.0,
                refresh_cooldown_seconds=5.0,
            )
            if settings.user_profile.mode == "id_token"
            else DisabledSigningKeyResolver()
        )
        try:
            await persistence_runtime.readiness.ensure_ready()
            if settings.installed_connectors is not None:
                await start_installed_connectors(persistence_runtime.database, settings.installed_connectors)
            await import_personal_tool_catalogue(persistence_runtime.database, factories.connector_ciphers.downstream_mcp)
            if manage_analytics:
                await analytics_runtime.ensure_ready()
            try:
                if metrics_enabled:
                    await metrics_server.start()
            except BaseException:
                if metrics_enabled:
                    await metrics_server.stop()
                raise
            try:
                async with open_admin_sdk_runtime() as sdk_runtime:
                    yield {
                        "profile_signing_key_resolver": resolver,
                        "admin_sdk_runtime": sdk_runtime,
                    }
            finally:
                if metrics_enabled:
                    await metrics_server.stop()
                flush_logging()
        finally:
            resolver.clear()
            try:
                if manage_analytics:
                    await analytics_runtime.shutdown()
            finally:
                if manage_persistence:
                    await persistence_runtime.shutdown()

    return lifespan


def create_app(*args: Any, **kwargs: Any) -> FastAPI:
    create_app_arguments = _resolve_create_app_arguments(*args, **kwargs)
    app_settings = create_app_arguments.settings or load_server_app_config(".env")
    return _create_application(
        create_app_arguments, app_settings,
        create_configured_analytics_runtime(app_settings), create_rest_metrics_recorder(),
    )


def create_app_with_dependency_factories(
    dependency_factories: ConnectorApiDependencyFactories,
    *args: Any, **kwargs: Any,
) -> FastAPI:
    create_app_arguments = _resolve_create_app_arguments(*args, **kwargs)
    if create_app_arguments.settings is not None:
        raise TypeError("create_app_with_dependency_factories() uses settings from its factories")
    app_settings = dependency_factories.settings
    return _assemble_application(
        create_app_arguments, app_settings,
        create_configured_analytics_runtime(app_settings), True,
        create_rest_metrics_recorder(), dependency_factories, True,
    )


def create_app_with_shared_persistence(
    persistence_runtime: PersistenceRuntime,
    analytics_runtime: TelemetryAnalyticsRuntime,
    metrics_recorder: RestMetricsRecorderExposer,
    *args: Any,
    **kwargs: Any,
) -> FastAPI:
    arguments = _resolve_create_app_arguments(*args, **kwargs)
    settings = arguments.settings or load_server_app_config(".env")
    settings.validate_rest_authentication()
    factories = ConnectorApiDependencyFactories.from_settings(settings, persistence_runtime)
    return _assemble_application(
        arguments, settings, analytics_runtime, False, metrics_recorder, factories, False,
    )


def _create_application(
    create_app_arguments: _CreateAppArguments,
    app_settings: APISettings,
    analytics_runtime: TelemetryAnalyticsRuntime,
    metrics_recorder: RestMetricsRecorderExposer,
) -> FastAPI:
    app_settings.validate_rest_authentication()
    persistence_runtime = ConfiguredPersistenceRuntimeProvider(
        app_settings.connector_store
    ).create()
    dependency_factories = ConnectorApiDependencyFactories.from_settings(app_settings, persistence_runtime)
    return _assemble_application(
        create_app_arguments, app_settings, analytics_runtime, True,
        metrics_recorder, dependency_factories, True,
    )


def _assemble_application(
    create_app_arguments: _CreateAppArguments,
    app_settings: APISettings,
    analytics_runtime: TelemetryAnalyticsRuntime,
    manage_analytics: bool,
    metrics_recorder: RestMetricsRecorderExposer,
    dependency_factories: ConnectorApiDependencyFactories,
    manage_persistence: bool,
) -> FastAPI:
    app_settings.validate_rest_authentication()
    persistence_runtime = dependency_factories.persistence_runtime
    metrics_server = create_rest_metrics_http_server(
        metrics_recorder, app_settings.rest.metrics_port
    )
    app = LifespanRootApiAppFactory(
        app_settings,
        lifespan=_create_configured_lifespan(
            metrics_server, dependency_factories, app_settings, app_settings.rest.metrics_enabled,
            analytics_runtime, manage_analytics, manage_persistence,
        ),
    ).create()
    verifier_factory = (
        SuppliedJwtVerifierFactory(create_app_arguments.admin_verifier)
        if create_app_arguments.admin_verifier is not None else JwtVerifierFactory()
    )
    application_failures = create_application_failure_signal()
    filesystem = FilesystemRestAppFactory(FilesystemRestRuntime(app_settings, persistence_runtime))

    identities = create_app_arguments.identities
    if identities is IdentitySource.CONFIGURED:
        identities = application_identities(app_settings)

    def provide_target_registry() -> GrantTargetRegistry:
        return identities.registry

    admin_routes = _mount_admin_app(
        app, app_settings, dependency_factories, app_settings, verifier_factory,
        create_app_arguments.oauth_dependencies, provide_target_registry, analytics_runtime, application_failures, filesystem,
    )
    _mount_personal_app(
        app, app_settings, dependency_factories, analytics_runtime, application_failures, filesystem, provide_target_registry,
    )
    filesystem.mount_transfer(app, provide_target_registry)
    _mount_personal_oauth_callback_app(app, app_settings, dependency_factories, application_failures)
    _mount_system_app(app, dependency_factories)
    public_install_router = APIRouter()
    public_install_router.include_router(install_router)
    public_install_router.include_router(public_install_claim_router)
    install_app = SubApiAppFactory(title="umbod-install-api", router=public_install_router).create()
    _attach_dependency_factories(install_app, dependency_factories)
    app.mount("/api/install", install_app)
    app.user_middleware.extend([
        Middleware(
            AdminRestMetricsMiddleware, recorder=metrics_recorder, routes=admin_routes,
            mount_path="/api/admin", application_failures=application_failures,
        ),
        Middleware(
            RestCookieCsrfMiddleware,
            site_base_url=app_settings.endpoints.site_base_url,
            allowed_origins=app_settings.cors.origins,
        ),
        Middleware(
            RestAuthenticationMiddleware,
            identities=identities,
            settings=app_settings,
            admin_verifier_factory=verifier_factory,
            user_verifier_factory=create_app_arguments.user_verifier_factory,
        ),
    ])
    app.add_middleware(PersonalOAuthQueryRedactionMiddleware)
    app.add_middleware(InstallClaimQueryRedactionMiddleware)
    app.add_middleware(SetupPrivacyMiddleware)
    return app
