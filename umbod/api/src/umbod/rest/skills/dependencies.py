from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.configuration import SkillSourceConfigurationFailure
from umbod.core.skills.ports import SkillSourceConfigurationStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


async def get_skill_source_store(
    factories: Annotated[
        ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
    ],
) -> SkillSourceConfigurationStore:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except OSError, PersistenceStartupError:
        raise HTTPException(
            status_code=503,
            detail={"code": SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE},
        ) from None
    return DatabaseSkillSourceConfigurationStore(runtime.database)
