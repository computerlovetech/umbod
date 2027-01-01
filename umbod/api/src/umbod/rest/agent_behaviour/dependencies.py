from typing import Annotated

from fastapi import Depends

from umbod.config.identity_policy import local_mcp_simulation_enabled
from umbod.core.agent_behaviour import AgentBehaviourService, create_agent_behaviour_service_with_defaults
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


def get_agent_behaviour_service(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> AgentBehaviourService:
    return create_agent_behaviour_service_with_defaults(
        factories.persistence_runtime.database, reporting_enabled=local_mcp_simulation_enabled(factories.settings),
    )
