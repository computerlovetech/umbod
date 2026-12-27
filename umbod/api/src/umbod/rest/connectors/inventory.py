from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Literal, assert_never, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, ValidationError

from umbod.config import AppConfig
from umbod.core.administrator.connectors.native_inventory import (
    NativeConnectorNotFound,
    NativeConnectorSummary,
    NativeInventory,
)
from umbod.core.capabilities.descriptions import ConnectorKind
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.portable.managed.catalog import PortableConnectorCatalog
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedConnectorSummary,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.persistence import (
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
)
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.publishing import ConnectorPublishingStore
from umbod.proxies import Model
from umbod.rest.authentication.deps import get_verified_access_claims
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import require_settings_administrator

from .dependencies import (
    get_connector_capability_description_override_store,
    get_connector_publishing_store,
    get_inventory_definitions,
)
from .downstream_mcp.dependencies import (
    get_downstream_connector_inventory_reader,
    get_downstream_connector_queries,
    get_downstream_stores,
    get_public_mcp_base_url,
)
from .downstream_mcp.errors import present_downstream_mcp_error
from .downstream_mcp.presentation import connector_response, summary_response
from .downstream_mcp.schemas import ConnectorResponse, ConnectorSummaryResponse
from .native.dependencies import get_connector_registry
from .portable.dependencies import (
    canonical_managed_id,
    get_portable_catalog_database,
    get_portable_connector_catalog,
)
from .portable.routes import PortableCatalogRoute


class InventoryRoute(PortableCatalogRoute):
    validation_error_code = "invalid_inventory_request"


class InvalidInventoryRequest(Model):
    code: Literal["invalid_inventory_request"]


class InventoryValidationError(Model):
    detail: InvalidInventoryRequest


router = APIRouter(
    prefix="/connectors/inventory", tags=["connector inventory"], route_class=InventoryRoute,
    responses={422: {"model": InventoryValidationError, "description": "Invalid connector inventory request"}},
)


class PortableInventorySummary(Model):
    id: UUID
    display_name: str
    description: str
    status: Literal["inactive"]
    configured: bool


class NativeSection(Model):
    kind: Literal["native"]
    status: Literal["available"]
    connectors: tuple[NativeConnectorSummary, ...]


class DownstreamSection(Model):
    kind: Literal["downstream_mcp"]
    status: Literal["available"]
    connectors: tuple[ConnectorSummaryResponse, ...]


class PortableSection(Model):
    kind: Literal["portable"]
    status: Literal["available"]
    connectors: tuple[PortableInventorySummary, ...]


class Unavailable(Model):
    kind: ConnectorKind
    status: Literal["unavailable"]


type AvailableSection = Annotated[
    NativeSection | DownstreamSection | PortableSection,
    Field(discriminator="kind"),
]


class InventoryResponse(Model):
    items: tuple[AvailableSection | Unavailable, ...]


type Publishing = Callable[[], Awaitable[ConnectorPublishingStore]]
type Detail = NativeConnectorSummary | ConnectorResponse | ManagedConnectorSummary
Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]


def get_inventory_publishing(factories: Factories) -> Publishing:
    return lambda: get_connector_publishing_store(factories)


@dataclass(frozen=True)
class Inventory:
    factories: ConnectorApiDependencyFactories
    publishing: Publishing
    portable_catalog: Callable[[], Awaitable[PortableConnectorCatalog]]

    async def native_reader(self) -> NativeInventory:
        return NativeInventory(
            get_connector_registry(self.factories), self.factories.persistence_runtime.database, await self.publishing(),
        )

    async def native(self) -> tuple[NativeConnectorSummary, ...]:
        return await (await self.native_reader()).list_connectors()

    async def downstream(self) -> tuple[ConnectorSummaryResponse, ...]:
        reader = get_downstream_connector_inventory_reader(
            get_inventory_definitions(self.factories), await self.publishing(), self.factories,
        )
        return tuple(summary_response(item) for item in await reader.read())

    async def portable(self) -> tuple[PortableInventorySummary, ...]:
        connectors = await (await self.portable_catalog()).list_connectors()
        return tuple(
            PortableInventorySummary(
                id=item.connector_id, display_name=item.name, description=item.description,
                status=item.status, configured=item.configured,
            )
            for item in connectors
        )

    async def downstream_detail(self, connector_id: str) -> ConnectorResponse:
        stores = await get_downstream_stores(self.factories)
        queries = get_downstream_connector_queries(stores, await self.publishing())
        try:
            return await connector_response(
                queries, await queries.get(connector_id), get_public_mcp_base_url(self.factories),
                await get_connector_capability_description_override_store(self.factories),
            )
        except DownstreamConnectorNotFoundError as error:
            raise present_downstream_mcp_error(error) from error


def get_inventory(
    request: Request, factories: Factories, config: Annotated[AppConfig, Depends(get_app_config)],
    publishing: Annotated[Publishing, Depends(get_inventory_publishing)],
) -> Inventory:
    async def portable() -> PortableConnectorCatalog:
        administrator = require_settings_administrator(request, config, get_verified_access_claims(request))
        database = await get_portable_catalog_database(administrator, factories)
        return get_portable_connector_catalog(database)

    return Inventory(factories, publishing, portable)


InventoryAccess = Annotated[Inventory, Depends(get_inventory)]


async def _section(inventory: Inventory, kind: ConnectorKind, *, scoped: bool) -> AvailableSection | Unavailable:
    try:
        if kind == "native":
            return NativeSection(kind=kind, status="available", connectors=await inventory.native())
        if kind == "downstream_mcp":
            return DownstreamSection(kind=kind, status="available", connectors=await inventory.downstream())
        if kind == "portable":
            return PortableSection(kind=kind, status="available", connectors=await inventory.portable())
        assert_never(kind)
    except (ManagedCatalogUnavailable, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
            PersistenceStartupError, OSError, ValidationError, HTTPException):
        if scoped:
            raise
        return Unavailable(kind=kind, status="unavailable")


@router.get("")
async def list_connectors(
    inventory: InventoryAccess, kind: Annotated[list[ConnectorKind], Query(default_factory=list, max_length=1)],
) -> InventoryResponse:
    items = [await _section(inventory, selected, scoped=bool(kind)) for selected in kind or get_args(ConnectorKind)]
    return InventoryResponse(items=tuple(items))


@router.get("/{connector_kind}/{connector_id}")
async def read_connector(connector_kind: ConnectorKind, connector_id: str, inventory: InventoryAccess) -> Detail:
    if connector_kind == "downstream_mcp":
        return await inventory.downstream_detail(connector_id)
    if connector_kind == "native":
        reader = await inventory.native_reader()
        try:
            return await reader.read_summary(connector_id)
        except NativeConnectorNotFound:
            raise HTTPException(404, detail="Connector not found") from None
    if connector_kind == "portable":
        catalog = await inventory.portable_catalog()
        return await catalog.read_summary(canonical_managed_id(connector_id))
    assert_never(connector_kind)
