from typing import Annotated, Self

from pydantic import Field, ValidatorFunctionWrapHandler, WrapValidator

from umbod.core.agent_tokens.models import (
    AgentCredentialMetadata,
    AgentTokenModel,
    CreateAgent,
    DisplayName,
    IssuedAgentCredential,
    Memberships,
    Revision,
)
from umbod.core.credential_expiry import CredentialExpiry
from umbod.core.groups.models import GroupInstance
from umbod.proxies import Model


def _wire_expiry(value: object, validate: ValidatorFunctionWrapHandler) -> CredentialExpiry:
    if value is not None and (not isinstance(value, str) or "T" not in value):
        raise ValueError("Expected a timestamp with timezone or null")
    try:
        return validate(value)
    except OverflowError:
        raise ValueError("Timestamp outside UTC range") from None


WireExpiry = Annotated[CredentialExpiry, WrapValidator(_wire_expiry)]


class CreateAgentTokenRequest(CreateAgent):
    expires_at: WireExpiry


class RotateAgentTokenRequest(AgentTokenModel):
    expires_at: WireExpiry


class UpdateAgentRequest(AgentTokenModel):
    display_name: DisplayName
    memberships: Memberships
    expected_revision: Revision


class AgentTokenMetadataResponse(AgentCredentialMetadata):
    stale_memberships: tuple[GroupInstance, ...]

    @classmethod
    def from_metadata(
        cls, metadata: AgentCredentialMetadata, stale: tuple[GroupInstance, ...]
    ) -> Self:
        return cls(**dict(metadata), stale_memberships=stale)


class IssuedAgentTokenResponse(Model):
    metadata: AgentTokenMetadataResponse
    token: str = Field(repr=False)

    @classmethod
    def from_issued(cls, issued: IssuedAgentCredential) -> Self:
        return cls(
            metadata=AgentTokenMetadataResponse.from_metadata(issued.metadata, ()),
            token=issued.token.get_secret_value(),
        )
