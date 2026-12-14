from typing import Literal

from umbod.core.publishing import ConnectorPublishingStore
from umbod.rest.connectors.schemas import ConnectorPublicationStatus

NativeAvailableAction = Literal["configure", "publish", "unpublish"]


async def resolve_publication_status(
    *,
    connector_id: str,
    publishing_store: ConnectorPublishingStore,
    is_configured: bool,
) -> ConnectorPublicationStatus:
    if await publishing_store.is_published(connector_id):
        return "published"
    if await publishing_store.was_previously_published(connector_id):
        return "unpublished"
    if is_configured:
        return "draft"
    return "unconfigured"


def native_available_actions(status: ConnectorPublicationStatus) -> list[NativeAvailableAction]:
    if status == "published":
        return ["configure", "unpublish"]
    if status in {"draft", "unpublished"}:
        return ["configure", "publish"]
    return ["configure"]
