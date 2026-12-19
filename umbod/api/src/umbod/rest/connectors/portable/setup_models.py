from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator
from pydantic_core import ErrorDetails

from umbod.core.connectors.portable.managed.catalog_models import ManagedConfigurationField
from umbod.core.connectors.portable.setup import AttentionReason, NeedsAttention, Ready, WaitingForUser
from umbod.core.connectors.portable.setup.models import ConfigurationInput, TargetReview
from umbod.proxies import Model

from .target_interfaces import TARGETS, TargetApproval, TargetReviewFields


class SetupPublication(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    connector_id: UUID
    active_revision_id: UUID

    @field_validator("connector_id", "active_revision_id", mode="before")
    @classmethod
    def canonical_id(cls, value: object) -> UUID:
        if not isinstance(value, str) or str(identifier := UUID(value)) != value:
            raise ValueError("Expected a canonical UUID")
        return identifier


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
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    expires_at: datetime
    configuration_fields: tuple[ManagedConfigurationField, ...]
    configuration: dict[str, str] = Field(repr=False)


class ReadyResponse(Model):
    status: Literal["ready"]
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
            status="waiting_for_user",
            connector_id=result.connector_id,
            connector_name=result.connector_name,
            active_revision_id=result.active_revision_id,
            **TARGETS.reviews(result.targets),
            expires_at=result.expires_at,
            configuration_fields=result.configuration_fields,
            configuration=result.configuration,
        )
    if isinstance(result, Ready):
        return ReadyResponse(status="ready", connector_id=result.connector_id)
    return NeedsAttentionResponse(status="needs_attention", reason=result.reason)
