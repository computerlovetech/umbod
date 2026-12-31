from typing import TYPE_CHECKING
from uuid import UUID

from ..errors import PolicyUnavailable
from .models import CreateNamespaceMetadata, NamespaceDetails, NamespaceGroupAccess, NamespaceSummary, NamespaceWriteResult, SaveNamespaceMetadata, SharedNamespaceView
from .ports import NamespaceRegistry


if TYPE_CHECKING:
    from ..authorization.managed import FilesystemCaller
    from ..authorization.ports import FilesystemIdentityResolver


def shared_view(details: NamespaceDetails) -> SharedNamespaceView:
    policy = details.policy
    return SharedNamespaceView(
        description=details.description, root_revision=details.root_revision,
        id=policy.id, root_node_id=policy.root_node_id, name=policy.name, revision=policy.revision,
        groups=[NamespaceGroupAccess(group_id=grant.principal.id, access=grant.access) for grant in policy.grants],
    )


class NamespaceService:
    def __init__(self, registry: NamespaceRegistry, resolver: FilesystemIdentityResolver) -> None:
        self._registry = registry
        self._resolver = resolver

    async def list(self, caller: FilesystemCaller) -> list[NamespaceSummary]:
        return await self._registry.list_visible(caller, self._resolver)


class NamespaceManagementService:
    def __init__(self, registry: NamespaceRegistry, issuer: str) -> None:
        if not issuer.strip():
            raise PolicyUnavailable()
        self._registry = registry
        self._issuer = issuer

    async def list(self) -> list[SharedNamespaceView]:
        details = [entry for entry in await self._registry.list() if entry.policy.kind == "shared"]
        if any(entry.policy.issuer != self._issuer for entry in details):
            raise PolicyUnavailable()
        return [shared_view(entry) for entry in sorted(details, key=lambda entry: (entry.policy.name, str(entry.policy.id)))]

    async def create(self, command: CreateNamespaceMetadata) -> NamespaceWriteResult:
        return await self._registry.create(command, self._issuer)

    async def save(self, namespace_id: UUID, command: SaveNamespaceMetadata) -> NamespaceWriteResult:
        return await self._registry.save(namespace_id, command, self._issuer)
