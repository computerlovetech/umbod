from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, HTTPException

from umbod.core.connectors.setup import utc_now
from umbod.core.persistence import Database
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.configuration import SkillSourceConfigurationFailure
from umbod.core.skills.github_app_ports import (
    GitHubAppConnectionVerifier,
    GitHubSkillSourceGateway,
)
from umbod.core.skills.github_app_store import DatabaseGitHubAppConnections
from umbod.core.skills.grant_catalogue import (
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueReader,
)
from umbod.core.skills.grant_catalogue_store import DatabaseSkillGrantCatalogueReader
from umbod.core.skills.management import SkillSourceManagement, SourceManagement, validate_source
from umbod.core.skills.ports import (
    SkillSnapshotStore,
    SkillSourceAccessChecker,
    SkillSourceConfigurationStore,
    SkillSourceReader,
)
from umbod.core.skills.setup import SkillSourceSetup
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.core.skills.sync import SkillSync
from umbod.infrastructure import (
    create_github_app_private_key_store,
    open_github_skill_reader,
)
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


def get_skill_source_setup(database: SkillDatabase) -> SkillSourceSetup:
    return SkillSourceSetup(database, utc_now)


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


def get_github_app_connections(
    factories: SkillFactories,
) -> DatabaseGitHubAppConnections:
    storage = factories.settings.oauth_storage
    private_keys = create_github_app_private_key_store(
        storage.directory, storage.encryption_key
    )
    return DatabaseGitHubAppConnections(
        factories.persistence_runtime.database, private_keys
    )


async def get_github_skill_reader(
    connections: Annotated[
        DatabaseGitHubAppConnections, Depends(get_github_app_connections)
    ],
) -> AsyncIterator[GitHubSkillSourceGateway]:
    async with open_github_skill_reader(connections) as reader:
        yield reader


GitHubReader = Annotated[GitHubSkillSourceGateway, Depends(get_github_skill_reader)]


def get_github_app_connection_verifier(
    reader: GitHubReader,
) -> GitHubAppConnectionVerifier:
    return reader


def get_skill_source_access_checker(reader: GitHubReader) -> SkillSourceAccessChecker:
    return reader


def get_skill_source_management(
    store: Annotated[SkillSourceConfigurationStore, Depends(get_skill_source_store)],
    checker: Annotated[SkillSourceAccessChecker, Depends(get_skill_source_access_checker)],
) -> SkillSourceManagement:
    return SourceManagement(store, checker, validate_source)


def get_skill_source_reader(reader: GitHubReader) -> SkillSourceReader:
    return reader


async def get_skill_sync(
    store: Annotated[SkillSnapshotStore, Depends(get_skill_snapshot_store)],
    reader: Annotated[SkillSourceReader, Depends(get_skill_source_reader)],
) -> SkillSync:
    return SkillSync(reader, store)
