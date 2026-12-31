from typing import Annotated

from fastapi import Depends, Request

from umbod.config import AppConfig
from umbod.core.administrator import AdministratorAccess
from umbod.core.persistence import Database
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config


DEPENDENCY_FACTORIES_STATE_KEY = "connector_api_dependency_factories"


def get_connector_api_dependency_factories(request: Request) -> ConnectorApiDependencyFactories:
    factories = getattr(request.state, DEPENDENCY_FACTORIES_STATE_KEY, None)
    if not isinstance(factories, ConnectorApiDependencyFactories):
        raise RuntimeError("Connector API dependency factories are not wired")
    return factories


async def get_ready_database(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> Database:
    runtime = factories.persistence_runtime
    await runtime.readiness.ensure_ready()
    return runtime.database


def get_administrator_access(
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> AdministratorAccess:
    return AdministratorAccess(config.admin_authentication.required_membership)


ReadyDatabaseDependency = Annotated[Database, Depends(get_ready_database)]
AdministratorAccessDependency = Annotated[AdministratorAccess, Depends(get_administrator_access)]
