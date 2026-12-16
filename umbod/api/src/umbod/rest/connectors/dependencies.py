from typing import Annotated

from fastapi import Depends

from umbod.core.activation import ActivationStore
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionOverrideStore
from umbod.core.connectors.downstream_mcp.stores import ConnectorDefinitionStore
from umbod.core.invocation import (
    ConnectorInvocationPolicyStore,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.publishing import ConnectorPublishingStore
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


def get_inventory_definitions(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> ConnectorDefinitionStore:
    return factories.downstream_mcp_definition_store.create()


async def get_connector_publishing_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorPublishingStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return await dependency_factories.connector_publishing_store.create()


async def get_connector_invocation_policy_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorInvocationPolicyStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return DatabaseConnectorInvocationPolicyStore(
        dependency_factories.persistence_runtime.database
    )


async def get_capability_activation_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ActivationStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return await dependency_factories.capability_activation_store.create()


async def get_connector_capability_description_override_store(
    dependency_factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> ConnectorCapabilityDescriptionOverrideStore:
    await dependency_factories.persistence_runtime.readiness.ensure_ready()
    return await dependency_factories.connector_capability_description_override_store.create()
