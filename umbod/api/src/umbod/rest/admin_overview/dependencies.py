from typing import Annotated

from fastapi import Depends

from umbod.core.admin_overview.service import AdminOverviewService
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .reader import DatabaseOverviewReader


async def get_admin_overview_service(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories),
    ],
) -> AdminOverviewService:
    await factories.persistence_runtime.readiness.ensure_ready()
    return AdminOverviewService(
        DatabaseOverviewReader(factories.persistence_runtime.database),
    )
