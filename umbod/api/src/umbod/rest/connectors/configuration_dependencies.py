from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Path, Request

from umbod.config import AppConfig
from umbod.core.administrator.connectors.native_configuration import NativeConfiguration
from umbod.core.configuration.admin import NativeSettings
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.probe import DownstreamMcpProbe
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.core.connectors.native.registry import ConnectorDefinitionFilter
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.signals import SignalPublisher
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config

from .dependencies import get_connector_publishing_store
from .downstream_mcp.dependencies import (
    get_downstream_connections,
    get_downstream_connector_preparation,
    get_downstream_connector_probe,
    get_downstream_connector_queries,
    get_downstream_connector_updater,
    get_downstream_infrastructure_settings,
    get_downstream_stores,
    get_public_tool_identity_source,
    get_public_tool_name_validator,
)
from .icons import get_favicon_discovery, get_icon_application_failures
from .native.dependencies import get_configuration_cipher, get_connector_registry
from .portable.dependencies import PortableTarget, portable_target

Factories = Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)]
Settings = Annotated[AppConfig, Depends(get_app_config)]
type Form = NativeConfiguration | PortableTarget


async def get_configuration_form(
    connector_kind: Literal["native", "portable"], connector_id: str,
    request: Request, config: Settings, factories: Factories,
) -> Form:
    if connector_kind == "portable":
        return await portable_target(connector_id, request, config, factories)
    return await get_native_form(connector_kind, connector_id, factories)


async def get_native_form(
    _kind: Annotated[Literal["native"], Path(alias="connector_kind")], connector_id: str, factories: Factories,
) -> NativeConfiguration:
    registry = get_connector_registry(factories)
    definition = registry.get_connector_definition(connector_id, ConnectorDefinitionFilter(availability="available"))
    if definition is None:
        raise HTTPException(404, detail="Connector is not available for configuration")
    await factories.persistence_runtime.readiness.ensure_ready()
    settings = NativeSettings(connector_id, definition.configuration_schema, get_configuration_cipher(factories))
    return NativeConfiguration(definition, registry, factories.persistence_runtime.database, settings)


type ProbeFactory = Callable[[DownstreamMcpStores], AbstractAsyncContextManager[DownstreamMcpProbe]]


def get_configuration_probe_factory(
    factories: Factories,
    failures: Annotated[SignalPublisher[ApplicationFailure], Depends(get_icon_application_failures)],
) -> ProbeFactory:
    @asynccontextmanager
    async def open_probe(stores: DownstreamMcpStores) -> AsyncIterator[DownstreamMcpProbe]:
        connections = get_downstream_connections(get_downstream_infrastructure_settings(factories), stores)
        async with asynccontextmanager(get_favicon_discovery)(failures) as discovery:
            yield get_downstream_connector_probe(connections, discovery)

    return open_probe


async def get_configuration_writer(
    connector_kind: Literal["native", "downstream_mcp"], connector_id: str, factories: Factories,
    open_probe: Annotated[ProbeFactory, Depends(get_configuration_probe_factory)],
) -> AsyncIterator[NativeConfiguration | DownstreamConnectorUpdater]:
    if connector_kind != "downstream_mcp":
        yield await get_native_form(connector_kind, connector_id, factories)
        return
    stores = await get_downstream_stores(factories)
    publishing = await get_connector_publishing_store(factories)
    async with open_probe(stores) as probe:
        yield get_downstream_connector_updater(
            stores, publishing, get_downstream_connector_preparation(probe),
            get_downstream_connector_queries(stores, publishing), get_public_tool_name_validator(),
            get_public_tool_identity_source(get_connector_registry(factories)),
        )
