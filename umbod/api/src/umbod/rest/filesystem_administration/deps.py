from typing import Annotated

from fastapi import Depends

from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.persistence import Database
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.core.filesystem.namespaces import NamespaceManagement
from umbod.rest.filesystem.runtime import RequestFilesystemRuntime


async def get_policy_database(runtime: RequestFilesystemRuntime) -> Database:
    await runtime.persistence_runtime.readiness.ensure_ready()
    return runtime.persistence_runtime.database


def get_namespace_management(
    database: Annotated[Database, Depends(get_policy_database)],
    runtime: RequestFilesystemRuntime,
) -> NamespaceManagement:
    return create_filesystem_namespace_management(database=database, issuer=filesystem_managed_issuer(runtime.settings))
