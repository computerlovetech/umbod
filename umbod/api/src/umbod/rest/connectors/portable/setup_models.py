from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, TypeAdapter, ValidationError

from umbod.core.connectors.portable.managed.catalog_models import ManagedConfigurationField
from umbod.core.connectors.portable.setup.models import ConfigurationInput
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp,
    PortableHttpAuthenticationType,
    UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.setup import AttentionReason, NeedsAttention, Ready, WaitingForUser
from umbod.proxies import Model


class AnonymousApproval(UnauthenticatedPortableHttp):
    configuration: ConfigurationInput = Field(default_factory=dict, repr=False)

    def authentication(self) -> UnauthenticatedPortableHttp:
        return UnauthenticatedPortableHttp(origin=self.origin, authentication_type=self.authentication_type)


class BearerApproval(BearerPortableHttp):
    configuration: ConfigurationInput = Field(default_factory=dict, repr=False)

    def authentication(self) -> BearerPortableHttp:
        return BearerPortableHttp(origin=self.origin, authentication_type=self.authentication_type, bearer_token=self.bearer_token)


SETUP_APPROVAL_INPUT = TypeAdapter(Annotated[
    AnonymousApproval | BearerApproval,
    Field(discriminator="authentication_type"),
])


_APPROVAL_FIELDS = frozenset({"origin", "authentication_type", "bearer_token"})
_DISCRIMINATOR_ERRORS = frozenset({"union_tag_invalid", "union_tag_not_found"})


def approval_error_details(error: ValidationError) -> list[dict[str, list[str]]]:
    fields: set[str] = set()
    for issue in error.errors(include_input=False, include_context=False, include_url=False):
        if issue["type"] in _DISCRIMINATOR_ERRORS:
            fields.add("authentication_type")
            continue
        location = issue["loc"]
        if location and isinstance(location[-1], str) and location[-1] in _APPROVAL_FIELDS:
            fields.add(location[-1])
    return [{"loc": ["body", field]} for field in sorted(fields)]


class WaitingForUserResponse(Model):
    status: Literal["waiting_for_user"]
    connector_id: UUID
    connector_name: str
    active_revision_id: UUID
    target_id: str
    description: str
    origin: str
    authentication_type: PortableHttpAuthenticationType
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
            target_id=result.target_id,
            description=result.description,
            origin=result.origin,
            authentication_type=result.authentication_type,
            expires_at=result.expires_at,
            configuration_fields=result.configuration_fields,
            configuration=result.configuration,
        )
    if isinstance(result, Ready):
        return ReadyResponse(status="ready", connector_id=result.connector_id)
    return NeedsAttentionResponse(status="needs_attention", reason=result.reason)
