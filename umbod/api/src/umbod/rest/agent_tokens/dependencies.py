from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.config import AppConfig
from umbod.core.administrator import AdministratorAccess
from umbod.core.agent_tokens import AgentCredentialService, create_agent_credential_service
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config


async def get_agent_token_service(
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> AgentCredentialService:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except (OSError, PersistenceStartupError):
        raise HTTPException(status_code=503) from None
    return create_agent_credential_service(
        runtime.database,
        AdministratorAccess(config.admin_authentication.required_membership),
    )
