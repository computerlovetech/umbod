from umbod.core.filesystem.namespaces import (
    NamespaceGroupAccessPatcher, NamespaceManagement, NamespaceManagementService, NamespaceService,
)
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceGroupAccessPatcher, DatabaseNamespaceRegistry

from datetime import timedelta
from typing import assert_never

from umbod.core.group_grants.registry import GrantTargetRegistry

from umbod.core.filesystem import (
    AccessControlDriver,
    CreationService,
    FilesystemCreation,
    FilesystemTransactions,
    ContentDriver,
    Filesystem,
    NamespaceDriver,
)
from umbod.core.filesystem.authorization import AuthorizationService, FilesystemIdentityResolver
from umbod.core.filesystem.browsing import BrowsingService, FilesystemBrowsing
from umbod.core.filesystem.browsing.exploration import FilesystemBrowser, ScopedBrowsingExplorer
from umbod.core.filesystem.stores.exploration import DatabaseBrowseScopeReader
from umbod.core.filesystem.stores import DatabaseAccessControl, DatabaseNamespace, DatabaseFilesystemTransactions
from umbod.core.persistence import Database
from umbod.core.filesystem.uploads import UploadClock, UploadService
from umbod.core.filesystem.stores.uploads import DatabaseUploadTransactions

from umbod.core.filesystem.sharing import FilesystemSharing, SharingService
from umbod.core.filesystem.stores.sharing import DatabaseSharingTransactions
from umbod.core.filesystem.homes import HomeService
from umbod.core.filesystem.access import AccessMetadataService
from umbod.core.filesystem.stores.homes import DatabaseHomeTransactions

from .config import (
    ContentConfig,
    FilesystemConfig,
    InMemoryContentConfig,
    LocalContentConfig,
    S3ContentConfig,
)


def create_filesystem_namespaces(*, database: Database, resolver: FilesystemIdentityResolver) -> NamespaceService:
    return NamespaceService(DatabaseNamespaceRegistry(database), resolver)


def create_filesystem_namespace_management(*, database: Database, issuer: str) -> NamespaceManagement:
    return NamespaceManagementService(DatabaseNamespaceRegistry(database), issuer)


def create_namespace_group_access_patcher(*, database: Database, issuer: str) -> NamespaceGroupAccessPatcher:
    return DatabaseNamespaceGroupAccessPatcher(database, issuer)


def create_filesystem_homes(*, database: Database, resolver: FilesystemIdentityResolver) -> HomeService:
    return HomeService(resolver, DatabaseHomeTransactions(database))


def create_filesystem_access(
    *, database: Database, resolver: FilesystemIdentityResolver,
) -> AccessMetadataService:
    return AccessMetadataService(resolver, create_filesystem_transactions(database=database))


def create_filesystem_browsing(
    *, database: Database, resolver: FilesystemIdentityResolver
) -> FilesystemBrowsing:
    namespace = create_namespace_driver(database=database)
    return BrowsingService(
        namespace=namespace,
        resolver=resolver,
        transactions=create_filesystem_transactions(database=database),
        authorization=AuthorizationService(
            resolver=resolver,
            namespace=namespace,
            access_control=create_access_control_driver(database=database),
        ),
    )


def create_filesystem_explorer(
    *, database: Database, resolver: FilesystemIdentityResolver,
) -> FilesystemBrowser:
    return ScopedBrowsingExplorer(DatabaseBrowseScopeReader(database), resolver)


def create_filesystem_transactions(*, database: Database) -> FilesystemTransactions:
    return DatabaseFilesystemTransactions(database)


def create_filesystem_creation(
    *, database: Database, resolver: FilesystemIdentityResolver
) -> FilesystemCreation:
    return CreationService(resolver, create_filesystem_transactions(database=database))


def create_filesystem_uploads(
    *, database: Database, resolver: FilesystemIdentityResolver, content: ContentDriver,
    max_upload_bytes: int, clock: UploadClock,
) -> UploadService:
    return UploadService(
        resolver, DatabaseUploadTransactions(database), content, max_upload_bytes, clock,
        timedelta(hours=1),
    )


def create_filesystem_sharing(
    *, database: Database, resolver: FilesystemIdentityResolver, issuer: str,
    registry: GrantTargetRegistry,
) -> FilesystemSharing:
    transactions = DatabaseSharingTransactions(database, registry=registry)
    return SharingService(resolver, transactions, issuer)


def create_namespace_driver(*, database: Database) -> NamespaceDriver:
    return DatabaseNamespace(database)


def create_access_control_driver(*, database: Database) -> AccessControlDriver:
    return DatabaseAccessControl(database)


def create_content_driver(config: ContentConfig) -> ContentDriver:
    if isinstance(config, InMemoryContentConfig):
        from .inmemory import InMemoryContent

        return InMemoryContent()
    if isinstance(config, LocalContentConfig):
        from .local_content import LocalContent

        return LocalContent(config.directory)
    if isinstance(config, S3ContentConfig):
        from .s3.composition import create_s3_provider
        from .s3_content import S3Content

        return S3Content(config, create_s3_provider(config))
    assert_never(config)


def create_filesystem(config: FilesystemConfig, *, database: Database) -> Filesystem:
    return Filesystem(
        namespace=create_namespace_driver(database=database),
        content=create_content_driver(config.content),
    )
