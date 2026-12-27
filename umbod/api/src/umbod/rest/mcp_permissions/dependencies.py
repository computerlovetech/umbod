from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.core.activation import ActivationStore
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.administrator.grants.ports import AdministratorGrantSnapshotReader
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.ports import ManagedPermissionTargetReader
from umbod.core.permissions import AssignablePermissionCatalog, GroupPermissionStore
from umbod.core.permissions.composition import (
    compose_connector_permission_catalog,
)
from umbod.core.permissions.read_state import AssignableReadState
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.publishing import ConnectorPublishingStore
from umbod.rest.connectors.dependencies import (
    get_capability_activation_store,
    get_connector_publishing_store,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.mcp_permissions.assignable_reads import (
    PreparedAssignableCatalogs,
    get_assignable_read_state,
    get_prepared_assignable_catalogs,
)


async def get_administrator_grant_reader(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> AdministratorGrantSnapshotReader:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except (OSError, PersistenceStartupError):
        raise HTTPException(status_code=503, detail={"code": "storage_unavailable"}) from None
    return DatabaseAdministratorGrantReader(runtime.database)


async def get_group_permission_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> GroupPermissionStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return await dependency_factories.group_permission_store.create()


def get_sdk_permission_targets(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories),
    ],
) -> ManagedPermissionTargetReader:
    return DatabaseManagedConnectorCatalogStore(dependency_factories.persistence_runtime.database)


async def get_connector_permission_catalog(
    sdk_targets: Annotated[ManagedPermissionTargetReader, Depends(get_sdk_permission_targets)],
    publishing_store: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)],
    activation_store: Annotated[ActivationStore, Depends(get_capability_activation_store)],
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories),
    ],
) -> AssignablePermissionCatalog:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    definitions = dependency_factories.downstream_mcp_definition_store.create()
    return compose_connector_permission_catalog(
        StoreBackedDownstreamCapabilityCatalog(
            definitions, dependency_factories.downstream_mcp_catalog_store.create(),
        ),
        definitions,
        publishing_store,
        activation_store,
        sdk_targets,
    )


def get_assignable_permission_catalog(
    prepared: Annotated[PreparedAssignableCatalogs, Depends(get_prepared_assignable_catalogs)],
    state: Annotated[AssignableReadState, Depends(get_assignable_read_state)],
) -> AssignablePermissionCatalog:
    return compose_connector_permission_catalog(
        prepared.downstream, prepared.definitions,
        state.publishing, state.activations, prepared.sdk,
    )
