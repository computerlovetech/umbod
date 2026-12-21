from operator import not_
from typing import Annotated, Literal, Self, cast
from uuid import UUID

from pydantic import MISSING, ConfigDict, Field as ModelField, model_validator

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.models import PublicPath, StaticTokenHeaderType, validate_custom_header_name
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import ManualHint, PersonalOAuthHint, PersonalOAuthPrefill
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewMechanism, SetupActor, SetupOwner
from umbod.core.persistence import (
    Field, IntegerCodec, KeyCodec, PydanticJsonCodec, RowCodec, Table, TableIdentity, TextCodec,
)
from umbod.proxies import Model


class AuthenticationModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class UnspecifiedAuthentication(AuthenticationModel):
    auth_type: Literal["unspecified"] = "unspecified"


class NoAuthentication(AuthenticationModel):
    auth_type: Literal["none"]
    authorization_mode: Literal["shared"] = "shared"


class StaticAuthentication(AuthenticationModel):
    auth_type: Literal["static_bearer"]
    authorization_mode: Literal["shared"] = "shared"
    header_type: StaticTokenHeaderType = "bearer"
    custom_header_name: str = ModelField(default="", max_length=128)

    @model_validator(mode="after")
    def check_header(self) -> "StaticAuthentication":
        if self.custom_header_name:
            if self.header_type != "custom":
                raise ValueError("Unexpected header name")
            validate_custom_header_name(self.custom_header_name)
        return self


class OAuthAuthentication(AuthenticationModel):
    auth_type: Literal["oauth"]
    authorization_mode: Literal["personal", "shared"]


SetupAuthentication = Annotated[
    UnspecifiedAuthentication | NoAuthentication | StaticAuthentication | OAuthAuthentication,
    ModelField(discriminator="auth_type"),
]
CredentialAction = Literal["preserve", "replace", "remove"]


ConcreteAuthentication = Annotated[
    NoAuthentication | StaticAuthentication | OAuthAuthentication,
    ModelField(discriminator="auth_type"),
]
ReviewVersion = Annotated[int, ModelField(strict=True, ge=0)]


class BrowserCorrection(AuthenticationModel):
    review_version: ReviewVersion
    endpoint_url: str
    authentication: ConcreteAuthentication
    credential_action: CredentialAction


class Proposal(AuthenticationModel):
    kind: Literal["pending"]
    endpoint_url: str
    display_name: str
    capability_description: CapabilityDescription | Literal[""] = ""
    tool_name_prefix: ToolNamePrefix | Literal[""] = ModelField(default="", max_length=128)
    public_path: PublicPath | Literal[""] = ""
    authentication: SetupAuthentication = ModelField(default_factory=UnspecifiedAuthentication)
    credential_action: CredentialAction = "preserve"
    connector_id: str = ""
    expected_revision: str = ""
    correction: BrowserCorrection | Literal["original"] = "original"
    personal_oauth: PersonalOAuthPrefill | MISSING = MISSING
    metadata: PersonalOAuthHint | MISSING = MISSING

    @property
    def personal_creation(self) -> bool:
        return (
            isinstance(self.authentication, OAuthAuthentication) and self.authentication.authorization_mode == "personal"
            and not self.connector_id and not self.expected_revision and self.credential_action == "preserve"
            and self.correction == "original"
        )

    def validate_review(self, *, bound: bool) -> None:
        if not bound:
            if self.personal_oauth is not MISSING or self.metadata is not MISSING:
                raise ValueError("Unexpected personal review data")
            if not self.connector_id and (self.expected_revision or self.credential_action != "preserve" or self.correction != "original"):
                raise ValueError("Invalid creation")
            if isinstance(self.authentication, OAuthAuthentication):
                expected_mode = "shared" if self.connector_id else "personal"
                if self.authentication.authorization_mode != expected_mode:
                    raise ValueError("Invalid OAuth proposal")
            return
        if not self.personal_creation or self.metadata is MISSING:
            raise ValueError("Invalid personal creation")
        if isinstance(self.metadata, ManualHint):
            if (self.metadata.reason == "missing_endpoint") != (not self.endpoint_url):
                raise ValueError("Invalid endpoint hint")
        elif not self.endpoint_url or self.metadata.endpoint_url != self.endpoint_url:
            raise ValueError("Mismatched endpoint hint")

    @property
    def review_version(self) -> int:
        return 0 if self.correction == "original" else self.correction.review_version

    def effective(self) -> "Proposal":
        if self.correction == "original":
            return self
        return self.model_copy(update={
            "endpoint_url": self.correction.endpoint_url,
            "authentication": self.correction.authentication,
            "credential_action": self.correction.credential_action,
        })


class ReplacementIntent(AuthenticationModel):
    kind: Literal["personal_replacement"]
    connector_id: str = ModelField(min_length=1)
    expected_revision: str = ModelField(strict=True, pattern=r"^[0-9a-f]{64}$")
    expected_policy_revision: str = ModelField(strict=True, min_length=1, max_length=128)
    personal_oauth: PersonalOAuthPrefill


class ReplacementProposal(ReplacementIntent):
    installation_id: UUID


class Registration(AuthenticationModel):
    kind: Literal["registered"]
    connector_id: str
    authorization_mode: Literal["personal", "shared"]
    installation_id: str = ModelField(default="", exclude_if=not_)
    saved_policy_revision: str = ModelField(default="", max_length=128, exclude_if=not_)

    @model_validator(mode="after")
    def check_installation(self) -> Self:
        if self.installation_id or self.saved_policy_revision:
            if self.authorization_mode != "personal" or not self.installation_id.strip() or not self.saved_policy_revision.strip():
                raise ValueError("Invalid installation binding")
        return self


class Closed(AuthenticationModel):
    kind: Literal["closed"]
    reason: Literal["expired", "cancelled", "deleted", "configuration_changed"]


class PersonalReview(AuthenticationModel):
    owner: SetupOwner
    mechanism: ReviewMechanism

    def accepts(self, actor: SetupActor | MISSING) -> bool:
        return actor is not MISSING and actor.workspace_origin == self.owner.actor.workspace_origin


class ReviewRecord(AuthenticationModel):
    fingerprint: str
    expires_at: int
    state: Proposal | ReplacementProposal | Registration | Closed = ModelField(discriminator="kind")
    personal_review: PersonalReview | MISSING = MISSING
    decided_by: SetupActor | MISSING = MISSING

    @model_validator(mode="after")
    def check_review(self) -> Self:
        review = self.personal_review
        if isinstance(self.state, Proposal):
            self.state.validate_review(bound=review is not MISSING)
        if isinstance(self.state, ReplacementProposal) and review is MISSING:
            raise ValueError("Missing replacement binding")
        if review is MISSING or isinstance(self.state, (Proposal, ReplacementProposal)):
            if self.decided_by is not MISSING:
                raise ValueError("Unexpected review decision")
            return self
        if isinstance(self.state, Registration):
            if not self.state.installation_id:
                raise ValueError("Missing installation binding")
        elif self.state.reason != "cancelled":
            if self.decided_by is not MISSING:
                raise ValueError("Invalid personal review closure")
            return self
        if self.decided_by is MISSING or not review.accepts(self.decided_by):
            raise ValueError("Invalid review decision")
        return self


class ReviewKey(Model):
    setup_id: str


class ReviewRow(ReviewKey):
    idempotency_key: str
    purge_at: int
    record: ReviewRecord


_TABLE = TableIdentity("downstream_mcp_setups")
SETUP_ID = Field[ReviewRow, str](_TABLE, "setup_id", TextCodec())
IDEMPOTENCY_KEY = Field[ReviewRow, str](_TABLE, "idempotency_key", TextCodec())
PURGE_AT = Field[ReviewRow, int](_TABLE, "purge_at", IntegerCodec())
_RECORD = Field[ReviewRow, ReviewRecord](_TABLE, "record", PydanticJsonCodec(ReviewRecord))
SETUPS = Table(
    _TABLE,
    RowCodec(ReviewRow, cast(tuple[Field[ReviewRow, object], ...], (SETUP_ID, IDEMPOTENCY_KEY, PURGE_AT, _RECORD))),
    KeyCodec(ReviewKey, cast(tuple[Field[ReviewRow, object], ...], (SETUP_ID,))),
)
