from typing import Annotated

from fastapi import Depends

from umbod.core.activation.domain import ActivationStore
from umbod.core.administrator.connector_configuration.capability_catalog import CapabilityCatalog
from umbod.core.connectors.downstream_mcp.stores.ports import (
    ConnectorDefinitionReader,
    ToolCatalogStore,
)
from umbod.core.connectors.portable.managed.capability_descriptions import (
    DatabaseManagedCapabilityDescriptionReader,
)
from umbod.core.invocation.policy import ConnectorInvocationPolicyStore
from umbod.rest.connectors.dependencies import (
    get_capability_activation_store,
    get_connector_invocation_policy_store,
)
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores
from umbod.rest.connectors.portable.dependencies import get_portable_connector_catalog
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


def get_capability_catalog(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    activations: Annotated[ActivationStore, Depends(get_capability_activation_store)],
    policies: Annotated[ConnectorInvocationPolicyStore, Depends(get_connector_invocation_policy_store)],
) -> CapabilityCatalog:
    async def downstream() -> tuple[ConnectorDefinitionReader, ToolCatalogStore]:
        stores = await get_downstream_stores(factories)
        return stores.definitions, stores.catalogs

    return CapabilityCatalog(
        native=factories.connector_registry.create,
        downstream=downstream,
        portable=get_portable_connector_catalog(factories.persistence_runtime.database),
        portable_description=DatabaseManagedCapabilityDescriptionReader(factories.persistence_runtime.database).read,
        activations=activations,
        policies=policies,
    )
