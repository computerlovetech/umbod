from collections.abc import Iterable
from uuid import UUID

from umbod.core.messaging.stores.event_stream import append_event_in_session
from umbod.core.persistence import DatabaseSession

from .http_authentication import PortableHttpAuthenticationType, PortableHttpAuthorizationUnavailable
from .inventory_store import HTTP_ROWS
from .readiness_store import discovery_change
from .schema import (
    GENERATION_CONNECTOR, GENERATION_REVISION, GENERATION_TARGET, HTTP_AUTHENTICATION_CONNECTOR_ID,
    HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID, HTTP_BINDING_GENERATIONS,
    MANAGED_HTTP_AUTHENTICATION_TABLE,
)
from .target_binding_store import BindingRows, TargetBindingStore


HTTP_BINDINGS = TargetBindingStore(
    declarations=HTTP_ROWS,
    generations=BindingRows(HTTP_BINDING_GENERATIONS, GENERATION_CONNECTOR, GENERATION_REVISION, GENERATION_TARGET),
    credentials=BindingRows(
        MANAGED_HTTP_AUTHENTICATION_TABLE, HTTP_AUTHENTICATION_CONNECTOR_ID,
        HTTP_AUTHENTICATION_REVISION_ID, HTTP_AUTHENTICATION_TARGET_ID,
    ),
    conflict=PortableHttpAuthorizationUnavailable,
)


async def emit_provider_change(
    session: DatabaseSession, connector_id: UUID, *,
    providers: Iterable[tuple[str, PortableHttpAuthenticationType]], revoked: tuple[str, ...],
) -> None:
    event = discovery_change(connector_id)
    event.metadata.update({f"http_provider.{target}": provider for target, provider in providers})
    event.metadata.update({f"http_provider.{target}": "removed" for target in revoked})
    await append_event_in_session(session, event)
