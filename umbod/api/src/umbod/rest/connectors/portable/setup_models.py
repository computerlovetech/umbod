from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator
from pydantic_core import ErrorDetails

from umbod.core.connectors.portable.managed.catalog_models import ManagedConfigurationField
from umbod.core.connectors.portable.managed.configuration_schema import MAX_HTTP_TARGETS
from umbod.core.connectors.portable.setup import AttentionReason, NeedsAttention, Ready, WaitingForUser
from umbod.core.connectors.portable.setup.models import ConfigurationInput, HttpTargetReview
from umbod.proxies import Model

from .models import TargetAuthentication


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


class SetupApproval(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    configuration: ConfigurationInput = Field(repr=False)
    http_targets: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")], TargetAuthentication,
    ] = Field(max_length=MAX_HTTP_TARGETS, repr=False)


_APPROVAL_FIELDS = frozenset({"origin", "authentication_type", "bearer_token", "header_tokens", "token_endpoint", "client_id", "client_secret", "scopes"})
_DISCRIMINATOR_ERRORS = frozenset({"union_tag_invalid", "union_tag_not_found"})


def approval_error_details(issues: list[ErrorDetails], known_targets: set[str]) -> list[dict[str, list[str]]]:
    fields: set[tuple[str, ...]] = set()
    for issue in issues:
        match issue["loc"]:
            case ("configuration", *_):
                fields.add(("configuration",))
            case ("http_targets", str(target_id)) if target_id in known_targets and issue["type"] in _DISCRIMINATOR_ERRORS:
                fields.add(("http_targets", target_id, "authentication_type"))
            case ("http_targets", str(target_id), "none" | "bearer" | "header_token" | "oauth2", str(field), *_) if target_id in known_targets and field in _APPROVAL_FIELDS:
                fields.add(("http_targets", target_id, field))
    return [{"loc": ["body", *field]} for field in sorted(fields)]


class WaitingForUserResponse(Model):
    status: Literal["waiting_for_user"]
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    http_targets: tuple[HttpTargetReview, ...]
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
            http_targets=result.http_targets,
            expires_at=result.expires_at,
            configuration_fields=result.configuration_fields,
            configuration=result.configuration,
        )
    if isinstance(result, Ready):
        return ReadyResponse(status="ready", connector_id=result.connector_id)
    return NeedsAttentionResponse(status="needs_attention", reason=result.reason)
