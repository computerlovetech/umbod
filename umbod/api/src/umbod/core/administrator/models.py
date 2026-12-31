from datetime import datetime
from typing import Literal
from typing import Annotated

from pydantic import Field, StringConstraints

from umbod.core.identity.sdk import SDK_PERMISSION_ID_PATTERN
from umbod.core.publishing import PublishState

from .base import AdministratorModel
from .connector_configuration.models import ConnectorReference


SdkConnectorId = Annotated[str, Field(
    pattern=SDK_PERMISSION_ID_PATTERN,
    description="Use the exact sdk:<managed UUID> ID from list_connectors or sdk_connector_submit_revision, not a draft ID or operation name.",
)]


class SdkReference(AdministratorModel):
    connector_kind: Literal["sdk"]
    connector_id: SdkConnectorId


InventoryReference = Annotated[ConnectorReference | SdkReference, Field(discriminator="connector_kind")]


class ConnectorInventoryEntry(AdministratorModel):
    connector: InventoryReference
    display_name: str
    publication_state: PublishState
    authorization_mode: Literal["shared", "personal"]


class SearchObservedUsers(AdministratorModel):
    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    limit: int = Field(default=20, strict=True, ge=1, le=100)


class ObservedUserSummary(AdministratorModel):
    user_id: str
    name: str
    email: str
    last_seen_at: datetime


class ObservedUserMatches(AdministratorModel):
    users: tuple[ObservedUserSummary, ...]
    has_more: bool
