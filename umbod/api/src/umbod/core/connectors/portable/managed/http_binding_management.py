from uuid import UUID

from umbod.core.persistence import ReadSession
from umbod.proxies import Model

from .binding_management import BindingGroup, BindingStrategy, MissingBinding, SavedBinding
from .http_authentication import PortableHttpAuthenticationType
from .http_authentication_store import DatabasePortableHttpAuthenticationStore
from .http_inventory import HTTP_INVENTORY
from .pinned_source import PinnedTargets


class HttpBindingMetadata(Model):
    authentication_type: PortableHttpAuthenticationType


def http_binding_management(store: DatabasePortableHttpAuthenticationStore) -> BindingStrategy[HttpBindingMetadata]:
    async def read(session: ReadSession, connector_id: UUID, scope: PinnedTargets) -> BindingGroup[HttpBindingMetadata]:
        snapshot = await store.read_for_scope(session, connector_id, scope)
        bindings: dict[str, MissingBinding | SavedBinding[HttpBindingMetadata]] = {}
        for target in snapshot.targets:
            saved = snapshot.configured.get(target.target_id)
            if saved is None:
                bindings[target.target_id] = MissingBinding(status="missing")
            else:
                bindings[target.target_id] = SavedBinding[HttpBindingMetadata](
                    status="available" if saved.available else "unavailable", version=saved.version,
                    metadata=HttpBindingMetadata(authentication_type=saved.authentication.authentication_type),
                )
        return BindingGroup(snapshot.ready, bindings)

    return BindingStrategy(HTTP_INVENTORY, read)
