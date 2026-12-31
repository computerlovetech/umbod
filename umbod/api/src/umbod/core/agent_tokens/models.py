from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

from umbod.proxies import Model
from umbod.core.identity import UuidHex
from umbod.core.credential_expiry import CredentialExpiry
from umbod.core.groups.models import GroupInstance


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must not be blank")
    return value


NonblankText = Annotated[str, StringConstraints(strict=True), AfterValidator(_nonblank)]


class AgentTokenModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


def _unique_memberships(groups: tuple[GroupInstance, ...]) -> tuple[GroupInstance, ...]:
    ids = {_nonblank(group.group_id) for group in groups}
    if len(ids) != len(groups):
        raise ValueError("Duplicate group ID")
    return tuple(
        GroupInstance(group_id=group.group_id, instance_id=group.instance_id)
        for group in sorted(groups, key=lambda group: group.group_id)
    )


Memberships = Annotated[tuple[GroupInstance, ...], AfterValidator(_unique_memberships)]
Revision = Annotated[int, Field(strict=True, gt=0)]
DisplayName = Annotated[NonblankText, AfterValidator(str.strip)]


class CreateAgent(AgentTokenModel):
    display_name: DisplayName
    memberships: Memberships
    expires_at: CredentialExpiry


class UpdateAgent(AgentTokenModel):
    agent_id: UuidHex
    display_name: DisplayName
    memberships: Memberships
    expected_revision: Revision


class RotateAgentCredential(AgentTokenModel):
    agent_id: UuidHex
    expires_at: CredentialExpiry


class DeleteAgentCredential(AgentTokenModel):
    agent_id: UuidHex
    credential_id: UuidHex


class AgentCredentialStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class AgentCredentialMetadata(AgentTokenModel):
    agent_id: UuidHex
    display_name: NonblankText
    memberships: Memberships
    revision: Revision
    credential_id: UuidHex
    expires_at: CredentialExpiry
    status: AgentCredentialStatus

    @model_validator(mode="after")
    def require_independent_ids(self) -> Self:
        if self.agent_id == self.credential_id:
            raise ValueError("Agent and credential IDs must differ")
        return self


class IssuedAgentCredential(AgentTokenModel):
    metadata: AgentCredentialMetadata
    token: SecretStr = Field(repr=False, exclude=True)


class PublicMcpAgentIdentity(AgentTokenModel):
    agent_id: UuidHex
    credential_id: UuidHex
    audience: Literal["umbod:mcp"] = "umbod:mcp"


class StoredAgentCredential(AgentTokenModel):
    metadata: AgentCredentialMetadata
    removed: bool
    digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] = Field(
        repr=False, exclude=True
    )
