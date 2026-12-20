from typing import Annotated, Literal, cast

from pydantic import ConfigDict, Field as ModelField, model_validator

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.models import PublicPath, StaticTokenHeaderType, validate_custom_header_name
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


class Proposal(Model):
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


class Registration(Model):
    kind: Literal["registered"]
    connector_id: str
    authorization_mode: Literal["personal", "shared"]


class Closed(Model):
    kind: Literal["closed"]
    reason: Literal["expired", "cancelled", "deleted", "configuration_changed"]


class ReviewRecord(Model):
    fingerprint: str
    expires_at: int
    state: Proposal | Registration | Closed = ModelField(discriminator="kind")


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
