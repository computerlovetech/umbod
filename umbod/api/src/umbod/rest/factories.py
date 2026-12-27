from umbod.build_identity import UMBOD_RELEASE
from umbod.http_metadata import HttpMetadataMiddleware
from starlette.types import ASGIApp
from umbod.config.group_membership import ConfiguredGroupMembershipSource
from umbod.core.capabilities.descriptions.stores.service import ConnectorCapabilityDescriptionOverrideStoreService
from umbod.core.capabilities.descriptions.factories import (
    ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory as InfrastructureConnectorCapabilityDescriptionOverrideStoreFactory,
)
from umbod.core.publishing.factories import (
    ConfiguredConnectorPublishingStoreFactory as InfrastructureConnectorPublishingStoreFactory,
)
from umbod.core.activation import create_capability_activation_store
from umbod.core.permissions.factories import create_group_permission_store

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from functools import cached_property
from typing import TYPE_CHECKING, Final, Protocol
from fastapi import APIRouter, FastAPI, Request
from fastapi.openapi.utils import get_openapi
from starlette.routing import BaseRoute
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from umbod.core.messaging import DatabaseEventStream
from messaging.ports import EventStream
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.activation import ActivationStore
from umbod.core.connectors.downstream_mcp.stores import (
    ConnectorDefinitionStore,
    ConnectorHealthStore,
    EncryptedCredentialStore,
    ToolCatalogStore,
)
from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.downstream_mcp.stores.catalogs import ToolCatalogStoreService
from umbod.core.connectors.downstream_mcp.stores.credentials import (
    EncryptedCredentialStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.definitions import (
    ConnectorDefinitionStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.health import (
    ConnectorHealthStoreService,
)
from umbod.core.connectors.downstream_mcp.stores.schema import (
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    CONNECTOR_HEALTH_TABLE,
    TOOL_CATALOG_TABLE,
)
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.permissions import GroupPermissionStore
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.rest.settings import APISettings


if TYPE_CHECKING:
    from umbod.rest.user_catalogue.ports import PersonalCatalogueStoreSupplier


class ConnectorPublishingStoreFactory(Protocol):
    async def create(self) -> ConnectorPublishingStore: ...


class CapabilityActivationStoreFactory(Protocol):
    async def create(self) -> ActivationStore: ...


class EventStreamFactory(Protocol):
    def create(self) -> EventStream | None: ...


class GroupPermissionStoreFactory(Protocol):
    async def create(self) -> GroupPermissionStore: ...


class DownstreamMcpDefinitionStoreFactory(Protocol):
    def create(self) -> ConnectorDefinitionStore: ...


class DownstreamMcpCredentialStoreFactory(Protocol):
    def create(self) -> EncryptedCredentialStore: ...


class DownstreamMcpCatalogStoreFactory(Protocol):
    def create(self) -> ToolCatalogStore: ...


class DownstreamMcpHealthStoreFactory(Protocol):
    def create(self) -> ConnectorHealthStore: ...


class HttpMetadataFastAPI(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        return HttpMetadataMiddleware(super().build_middleware_stack())


class RootApiAppFactory:
    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    def create(self) -> FastAPI:
        app = HttpMetadataFastAPI(
            title="umbod-api", version=UMBOD_RELEASE, docs_url=None, openapi_url=None, redoc_url=None
        )
        self._add_middleware(app)
        return app

    def _add_middleware(self, app: FastAPI) -> None:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=self.settings.cors.origins,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Allow", "ETag", "Group-Instance", "X-Umbod-Version", "X-Umbod-Revision", "X-Request-ID"],
        )


class LifespanRootApiAppFactory(RootApiAppFactory):
    def __init__(
        self,
        settings: APISettings,
        lifespan: Callable[
            [FastAPI], AbstractAsyncContextManager[Mapping[str, object]]
        ],
    ) -> None:
        super().__init__(settings)
        self.lifespan = lifespan

    def create(self) -> FastAPI:
        app = HttpMetadataFastAPI(
            title="umbod-api",
            version=UMBOD_RELEASE,
            docs_url=None,
            openapi_url=None,
            redoc_url=None,
            lifespan=self.lifespan,
        )
        self._add_middleware(app)
        return app


class SubApiAppFactory:
    def __init__(self, title: str, router: APIRouter) -> None:
        self.title = title
        self.router = router

    def create(self) -> FastAPI:
        return self.create_with_schema_routes(())

    def create_with_schema_routes(self, schema_routes: Sequence[BaseRoute]) -> FastAPI:
        sub_app = FastAPI(
            title=self.title,
            version=UMBOD_RELEASE,
            docs_url="/docs",
            openapi_url="/openapi.json",
            root_path_in_servers=False,
        )
        sub_app.include_router(self.router)
        sub_app.router.routes = [
            route
            for route in sub_app.router.routes
            if getattr(route, "path", "") != "/openapi.json"
        ]

        if schema_routes:
            _include_mounted_routes_in_openapi(sub_app, schema_routes)

        async def mounted_openapi(request: Request) -> JSONResponse:
            root_path = request.scope.get("root_path", "").rstrip("/")
            schema = dict(sub_app.openapi())
            schema["servers"] = [{"url": root_path or "/"}]
            return JSONResponse(schema)

        sub_app.add_route("/openapi.json", mounted_openapi, include_in_schema=False)
        return sub_app


def _include_mounted_routes_in_openapi(app: FastAPI, schema_routes: Sequence[BaseRoute]) -> None:
    def openapi_with_mounted_routes() -> dict[str, object]:
        if app.openapi_schema is None:
            app.openapi_schema = get_openapi(
                title=app.title, version=app.version, openapi_version=app.openapi_version,
                routes=[*app.routes, *schema_routes],
            )
        return app.openapi_schema

    app.openapi = openapi_with_mounted_routes


class ConnectorApiDependencyFactories:
    def __init__(
        self,
        *,
        connector_publishing_store: ConnectorPublishingStoreFactory,
        capability_activation_store: CapabilityActivationStoreFactory,
        event_stream: EventStreamFactory,
        group_permission_store: GroupPermissionStoreFactory,
        downstream_mcp_definition_store: DownstreamMcpDefinitionStoreFactory,
        downstream_mcp_credential_store: DownstreamMcpCredentialStoreFactory,
        downstream_mcp_catalog_store: DownstreamMcpCatalogStoreFactory,
        downstream_mcp_health_store: DownstreamMcpHealthStoreFactory,
        personal_catalogue_stores: "PersonalCatalogueStoreSupplier",
        connector_ciphers: ConnectorCiphers,
        settings: APISettings,
        persistence_runtime: PersistenceRuntime,
        group_membership_source: ConfiguredGroupMembershipSource,
    ) -> None:
        self.settings = settings
        self.group_membership_source: Final[ConfiguredGroupMembershipSource] = group_membership_source
        self.connector_publishing_store = connector_publishing_store
        self.capability_activation_store = capability_activation_store
        self.persistence_runtime = persistence_runtime
        self.connector_capability_description_override_store = (
            ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(
                persistence_runtime.database
            )
        )
        self.event_stream = event_stream
        self.group_permission_store = group_permission_store
        self.downstream_mcp_definition_store = downstream_mcp_definition_store
        self.downstream_mcp_credential_store = downstream_mcp_credential_store
        self.downstream_mcp_catalog_store = downstream_mcp_catalog_store
        self.downstream_mcp_health_store = downstream_mcp_health_store
        self.personal_catalogue_stores = personal_catalogue_stores
        self.connector_ciphers = connector_ciphers

    @classmethod
    def from_settings(
        cls,
        settings: APISettings,
        persistence_runtime: PersistenceRuntime,
    ) -> "ConnectorApiDependencyFactories":
        from umbod.rest.user_catalogue.store_supplier import ConfiguredPersonalCatalogueStoreSupplier

        connector_ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        return cls(
            connector_publishing_store=ConfiguredConnectorPublishingStoreFactory(
                persistence_runtime.database
            ),
            capability_activation_store=ConfiguredCapabilityActivationStoreFactory(
                persistence_runtime.database
            ),
            event_stream=ConfiguredEventStreamFactory(persistence_runtime.database),
            group_permission_store=ConfiguredGroupPermissionStoreFactory(
                persistence_runtime.database
            ),
            downstream_mcp_definition_store=ConfiguredDownstreamMcpDefinitionStoreFactory(
                persistence_runtime.database
            ),
            downstream_mcp_credential_store=ConfiguredDownstreamMcpCredentialStoreFactory(
                connector_ciphers.downstream_mcp, persistence_runtime.database
            ),
            downstream_mcp_catalog_store=ConfiguredDownstreamMcpCatalogStoreFactory(
                persistence_runtime.database
            ),
            downstream_mcp_health_store=ConfiguredDownstreamMcpHealthStoreFactory(
                persistence_runtime.database
            ),
            personal_catalogue_stores=ConfiguredPersonalCatalogueStoreSupplier(
                connector_ciphers, persistence_runtime
            ),
            connector_ciphers=connector_ciphers,
            settings=settings,
            persistence_runtime=persistence_runtime,
            group_membership_source=ConfiguredGroupMembershipSource(settings, persistence_runtime.database),
        )


class ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory:
    def __init__(self, database: Database) -> None:
        self._factory = (
            InfrastructureConnectorCapabilityDescriptionOverrideStoreFactory(database)
        )

    async def create(self) -> ConnectorCapabilityDescriptionOverrideStoreService:
        return await self._factory.create()


class ConfiguredConnectorPublishingStoreFactory:
    def __init__(self, database: Database) -> None:
        self._factory = InfrastructureConnectorPublishingStoreFactory(database)
        self._store: ConnectorPublishingStore | None = None

    async def create(self) -> ConnectorPublishingStore:
        if self._store is None:
            self._store = await self._factory()
        return self._store


class ConfiguredCapabilityActivationStoreFactory:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._store: ActivationStore | None = None

    async def create(self) -> ActivationStore:
        if self._store is None:
            self._store = await create_capability_activation_store(self.database)
        return self._store


class ConfiguredEventStreamFactory:
    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self) -> EventStream:
        return self._event_stream

    @cached_property
    def _event_stream(self) -> EventStream:
        return DatabaseEventStream(self._database)


class ConfiguredDownstreamMcpDefinitionStoreFactory:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self) -> ConnectorDefinitionStore:
        return ConnectorDefinitionStoreService(
            self.database, CONNECTOR_DEFINITION_TABLE
        )


class ConfiguredDownstreamMcpCredentialStoreFactory:
    def __init__(self, cipher: TextCipher, database: Database) -> None:
        self.cipher = cipher
        self.database = database

    def create(self) -> EncryptedCredentialStore:
        return EncryptedCredentialStoreService(
            self.database,
            CONNECTOR_CREDENTIAL_TABLE,
            self.cipher,
        )


class ConfiguredDownstreamMcpCatalogStoreFactory:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self) -> ToolCatalogStore:
        return ToolCatalogStoreService(self.database, TOOL_CATALOG_TABLE)


class ConfiguredDownstreamMcpHealthStoreFactory:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self) -> ConnectorHealthStore:
        return ConnectorHealthStoreService(self.database, CONNECTOR_HEALTH_TABLE)


class ConfiguredGroupPermissionStoreFactory:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._store: GroupPermissionStore | None = None

    async def create(self) -> GroupPermissionStore:
        if self._store is None:
            self._store = await create_group_permission_store(self.database)
        return self._store
