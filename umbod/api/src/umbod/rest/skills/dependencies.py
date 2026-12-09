from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.core.persistence import Database
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.configuration import SkillSourceConfigurationFailure
from umbod.core.skills.grant_catalogue import (
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueReader,
)
from umbod.core.skills.grant_catalogue_store import DatabaseSkillGrantCatalogueReader
from umbod.core.skills.ports import (
    SkillSnapshotStore,
    SkillSourceAccessChecker,
    SkillSourceConfigurationStore,
    SkillSourceReader,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.core.skills.sync import SkillSync
from umbod.infrastructure import open_public_github_skill_reader
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


SkillFactories = Annotated[
    ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)
]


async def _ready_database(
    factories: ConnectorApiDependencyFactories,
    unavailable: SkillGrantCatalogueFailure | SkillSourceConfigurationFailure,
) -> Database:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except OSError, PersistenceStartupError:
        raise HTTPException(
            status_code=503,
            detail={"code": unavailable},
        ) from None
    return runtime.database


async def get_skill_source_database(factories: SkillFactories) -> Database:
    return await _ready_database(
        factories, SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE
    )


SkillDatabase = Annotated[Database, Depends(get_skill_source_database)]


async def get_skill_grant_catalogue_reader(
    factories: SkillFactories,
) -> SkillGrantCatalogueReader:
    database = await _ready_database(
        factories, SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE
    )
    return DatabaseSkillGrantCatalogueReader(database)


async def get_skill_source_store(
    database: SkillDatabase,
) -> SkillSourceConfigurationStore:
    return DatabaseSkillSourceConfigurationStore(database)


async def get_skill_snapshot_store(database: SkillDatabase) -> SkillSnapshotStore:
    return DatabaseSkillSnapshotStore(database)


async def get_skill_source_access_checker() -> AsyncIterator[SkillSourceAccessChecker]:
    async with open_public_github_skill_reader() as reader:
        yield reader


async def get_skill_source_reader() -> AsyncIterator[SkillSourceReader]:
    async with open_public_github_skill_reader() as reader:
        yield reader


async def get_skill_sync(
    store: Annotated[SkillSnapshotStore, Depends(get_skill_snapshot_store)],
    reader: Annotated[SkillSourceReader, Depends(get_skill_source_reader)],
) -> SkillSync:
    return SkillSync(reader, store)
