from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field
from pydantic_core import ErrorDetails

from umbod.core.connectors.sdk.setup import AttentionReason, NeedsAttention, Ready, WaitingForUser
from umbod.core.connectors.sdk.settings import ConfigurationInput, SettingValue
from umbod.core.connectors.sdk.setup.models import SetupField, TargetReview, setup_fields
from umbod.proxies import Model

from .request_body import CanonicalId
from .target_interfaces import TARGETS, TargetApproval, TargetReviewFields


class SetupPublication(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    connector_id: CanonicalId
    active_revision_id: CanonicalId


class SetupApproval(TargetApproval):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    configuration: ConfigurationInput = Field(repr=False)


def approval_error_details(issues: list[ErrorDetails], targets: tuple[TargetReview, ...]) -> list[dict[str, list[str]]]:
    fields: set[tuple[str, ...]] = {("configuration",) for issue in issues if issue["loc"][:1] == ("configuration",)}
    groups = TARGETS.reviews(targets)
    for entry in TARGETS.entries:
        fields.update(entry.locations(issues, {item.target_id for item in groups[entry.field]}))
    return [{"loc": ["body", *field]} for field in sorted(fields)]


class WaitingForUserResponse(TargetReviewFields):
    status: Literal["waiting_for_user"]
    published: bool
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    expires_at: datetime
    configuration_fields: tuple[SetupField, ...]
    configuration: dict[str, SettingValue] = Field(repr=False)


class ReadyResponse(Model):
    status: Literal["ready"]
    published: bool
    connector_id: UUID


class NeedsAttentionResponse(Model):
    status: Literal["needs_attention"]
    reason: AttentionReason


type SetupResponse = Annotated[
    WaitingForUserResponse | ReadyResponse | NeedsAttentionResponse,
    Field(discriminator="status"),
]


def setup_response(result: WaitingForUser | Ready | NeedsAttention) -> SetupResponse:
    if isinstance(result, WaitingForUser):
        return WaitingForUserResponse(
            status="waiting_for_user", published=result.published,
            connector_id=result.connector_id,
            connector_name=result.connector_name,
            active_revision_id=result.active_revision_id,
            **TARGETS.reviews(result.targets),
            expires_at=result.expires_at,
            configuration_fields=setup_fields(result.configuration_fields),
            configuration=result.configuration,
        )
    if isinstance(result, Ready):
        return ReadyResponse(status="ready", connector_id=result.connector_id, published=result.published)
    return NeedsAttentionResponse(status="needs_attention", reason=result.reason)
