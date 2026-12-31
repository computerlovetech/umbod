from uuid import UUID

from umbod.core.filesystem.authorization import FilesystemIdentityResolver
from umbod.core.filesystem.browsing import FilesystemBrowsing
from umbod.core.filesystem.creation import FilesystemCreation
from umbod.core.filesystem.content import ContentService, FilesystemContent
from umbod.core.filesystem.updates import NodeUpdateService, FilesystemNodeUpdates
from umbod.core.filesystem.deletion import DeletionService, FilesystemDeletion
from umbod.core.group_grants.contracts import GrantTargetRegistry
from umbod.core.persistence import Database
from umbod.core.filesystem.ports import ContentDriver
from umbod.core.filesystem.homes import HomeService
from umbod.core.filesystem.namespaces import NamespaceService
from umbod.core.filesystem.access import AccessMetadataService
from umbod.core.filesystem.uploads import UploadService
from umbod.core.filesystem.uploads.service import SystemUploadClock
from umbod.core.filesystem.sharing import FilesystemSharing
from umbod.infrastructure import (
    create_filesystem_homes, create_filesystem_access, create_filesystem_namespaces,
    create_filesystem_browsing, create_filesystem_creation, create_filesystem_sharing,
    create_filesystem_transactions, create_filesystem_uploads,
)

from .ports import DownloadIssuer
from .nodes.links import FilesystemViewUrls
from .inline_content import MAX_UPLOAD_BYTES


class DatabaseFilesystemServiceFactory:
    def __init__(
        self, database: Database, content: ContentDriver, max_upload_bytes: int, managed_issuer: str,
        api_base_url: str, max_read_bytes: int, site_base_url: str, *, resolver: FilesystemIdentityResolver,
        download_issuer: DownloadIssuer, registry: GrantTargetRegistry,
    ) -> None:
        self._registry = registry
        self._resolver = resolver
        self._download_issuer = download_issuer
        self._view_urls = FilesystemViewUrls(site_base_url)
        self._database = database
        self._managed_issuer = managed_issuer
        self._content = content
        self._max_upload_bytes = max_upload_bytes
        self._api_base_url = api_base_url
        self._max_read_bytes = max_read_bytes

    def view_url(self, node_id: UUID) -> str:
        return self._view_urls.for_node(node_id)

    def read_max_bytes(self) -> int:
        return self._max_read_bytes

    def homes(self) -> HomeService:
        return create_filesystem_homes(database=self._database, resolver=self._resolver)

    def namespaces(self) -> NamespaceService:
        return create_filesystem_namespaces(database=self._database, resolver=self._resolver)

    def access(self) -> AccessMetadataService:
        return create_filesystem_access(database=self._database, resolver=self._resolver)

    def sharing(self) -> FilesystemSharing:
        return create_filesystem_sharing(
            database=self._database, resolver=self._resolver, issuer=self._managed_issuer, registry=self._registry,
        )

    def download_issuer(self) -> DownloadIssuer:
        return self._download_issuer

    def transfer_api_origin(self) -> str:
        return self._api_base_url

    def upload_sessions(self) -> UploadService:
        return create_filesystem_uploads(
            database=self._database, resolver=self._resolver,
            content=self._content, max_upload_bytes=self._max_upload_bytes, clock=SystemUploadClock(),
        )

    def uploads(self) -> UploadService:
        return create_filesystem_uploads(
            database=self._database, resolver=self._resolver,
            content=self._content, max_upload_bytes=min(self._max_upload_bytes, MAX_UPLOAD_BYTES), clock=SystemUploadClock(),
        )

    def content(self) -> FilesystemContent:
        return ContentService(
            self._resolver, create_filesystem_transactions(database=self._database),
            self._content, min(self._max_upload_bytes, MAX_UPLOAD_BYTES),
        )

    def updates(self) -> FilesystemNodeUpdates:
        return NodeUpdateService(
            self._resolver, create_filesystem_transactions(database=self._database),
        )

    def deletion(self) -> FilesystemDeletion:
        return DeletionService(
            self._resolver, create_filesystem_transactions(database=self._database),
        )

    def browsing(self) -> FilesystemBrowsing:
        return create_filesystem_browsing(
            database=self._database, resolver=self._resolver,
        )

    def creation(self) -> FilesystemCreation:
        return create_filesystem_creation(
            database=self._database, resolver=self._resolver,
        )
