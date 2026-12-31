from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends

from umbod.core.capabilities import (
    CachedCapabilityCatalog,
    CapabilityCatalog,
    InMemoryCapabilityCatalog,
)
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.catalog.definitions import InMemoryConnectorDefinitionReader
from umbod.core.connectors.downstream_mcp.models import uses_personal_oauth
from umbod.core.connectors.downstream_mcp.stores.ports import ConnectorDefinitionReader
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore, ManagedPermissionInventory
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.permissions.read_state import AssignableReadState, plan_assignable_state
from umbod.core.persistence import ReadPlan
from umbod.core.system_settings.store import read_settings_in_session
from umbod.core.tool_exposure import ExposureMode
from umbod.infrastructure import create_request_cache
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


@dataclass(frozen=True)
class PreparedAssignableState:
    permissions: AssignableReadState
    revisions: Mapping[str, int]
    default_mode: ExposureMode


@dataclass(frozen=True)
class PreparedAssignableCatalogs:
    downstream: CapabilityCatalog
    definitions: ConnectorDefinitionReader
    sdk: ManagedPermissionInventory
    connector_icons: Mapping[str, str]
    publication_connector_ids: tuple[str, ...]
    activation_connector_ids: tuple[str, ...]


async def get_prepared_assignable_catalogs(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories),
    ],
) -> PreparedAssignableCatalogs:
    await factories.persistence_runtime.readiness.ensure_ready()
    definition_list = await factories.downstream_mcp_definition_store.create().list()
    definitions = InMemoryConnectorDefinitionReader(definition_list)
    downstream_snapshot = await StoreBackedDownstreamCapabilityCatalog(
        definitions, factories.downstream_mcp_catalog_store.create(),
    ).list_snapshot()
    downstream = CachedCapabilityCatalog(
        InMemoryCapabilityCatalog(tuple(record.capability for record in downstream_snapshot.records)),
        create_request_cache(),
    )
    activation_ids = {record.capability.identity.connector_id for record in downstream_snapshot.records}
    publication_ids = activation_ids.union(
        definition.connector_id for definition in definition_list.definitions
        if uses_personal_oauth(definition)
    )
    sdk = await DatabaseManagedConnectorCatalogStore(factories.persistence_runtime.database).permission_inventory()
    return PreparedAssignableCatalogs(
        sdk=sdk,
        downstream=downstream,
        definitions=definitions,
        connector_icons=_unambiguous_connector_icons(
            downstream_snapshot.connector_icons,
            {sdk_permission_id(key): sdk.icons.get(key, "") for key in sdk.targets},
        ),
        publication_connector_ids=tuple(sorted(publication_ids)),
        activation_connector_ids=tuple(sorted(activation_ids)),
    )


def _unambiguous_connector_icons(*inventories: Mapping[str, str]) -> dict[str, str]:
    icons: dict[str, str] = {}
    for inventory in inventories:
        for connector_id, icon_url in inventory.items():
            icons[connector_id] = "" if connector_id in icons else icon_url
    return icons


async def get_assignable_read_state(
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories),
    ],
) -> PreparedAssignableState:
    default_mode = factories.settings.mcp.tool_exposure_default_mode
    if not prepared.publication_connector_ids and not prepared.sdk.targets:
        return PreparedAssignableState(AssignableReadState.empty(), {}, default_mode)
    plan = ReadPlan()
    reads = plan_assignable_state(
        plan, prepared.publication_connector_ids, prepared.activation_connector_ids,
    )
    async with factories.persistence_runtime.database.read_session() as session:
        results = await plan.execute(session)
        settings = await read_settings_in_session(session)
    return PreparedAssignableState(
        reads.resolve(results),
        {key: state.revision for key, state in settings.provider_exposure.items()},
        default_mode,
    )
