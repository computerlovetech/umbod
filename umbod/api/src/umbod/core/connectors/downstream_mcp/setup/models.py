import re
from dataclasses import dataclass, field
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from umbod.core.connectors.downstream_mcp.models import EndpointUrl
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import PersonalOAuthPrefill, PersonalOAuthProposal, PersonalOAuthReplacement
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthConfigurationResponse
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewMechanism
from umbod.core.connectors.portable.managed.http_authentication import canonical_http_origin
from umbod.core.connectors.downstream_setup_schema import (
    BrowserCorrection, ConcreteAuthentication, CredentialAction, SetupAuthentication, StaticAuthentication,
    UnspecifiedAuthentication,
)
from umbod.core.connectors.setup import SetupFailure, SetupReceipt


_CREDENTIAL_PATH = re.compile(
    r"/(?:sk[-_]|pk_live_|gh[pousr]_|github_pat_|xox[baprs]-|eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.|"
    r"(?:access[-_]?token|api[-_]?key|bearer|secret|token)/|[a-z0-9_-]{48,}(?:/|$))",
    re.ASCII | re.IGNORECASE,
)


def safe_review_endpoint(value: str) -> bool:
    path = urlsplit(value).path
    return (
        len(value) <= 2048 and value.isprintable() and "?" not in value and "#" not in value
        and bool(re.fullmatch(r"[a-zA-Z0-9._~/-]*", path))
        and "//" not in path and not {".", ".."}.intersection(path.split("/"))
        and not _CREDENTIAL_PATH.search(path)
    )


def _endpoint(value: str) -> str:
    matched = re.fullmatch(r"(https://[a-z0-9.-]+)(/[a-z0-9._~/-]*)?", value, re.ASCII | re.IGNORECASE)
    if not matched or not safe_review_endpoint(value):
        raise ValueError("Expected a public HTTPS endpoint with a non-secret path")
    path = matched[2] or "/"
    origin = canonical_http_origin(matched[1])
    if origin.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Expected a public HTTPS endpoint")
    return origin + path


def _name(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Expected a printable server name")
    return value


DownstreamSetupEndpoint = Annotated[str, Field(max_length=2048), AfterValidator(_endpoint)]
DownstreamSetupName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128), AfterValidator(_name)]


class ReprepareDownstreamSetup(BrowserCorrection):
    endpoint_url: Annotated[EndpointUrl, Field(max_length=2048)]

    @model_validator(mode="after")
    def check_public_fields(self) -> "ReprepareDownstreamSetup":
        if not safe_review_endpoint(self.endpoint_url):
            raise ValueError("Expected a non-secret endpoint")
        auth = self.authentication
        if isinstance(auth, StaticAuthentication) and auth.header_type == "custom" and not auth.custom_header_name:
            raise ValueError("Expected a custom header name")
        return self


@dataclass(frozen=True, slots=True)
class PrepareDownstreamSetup:
    endpoint_url: str
    display_name: str
    idempotency_key: UUID
    capability_description: str
    tool_name_prefix: str
    public_path: str
    authentication: SetupAuthentication = field(default_factory=UnspecifiedAuthentication)
    credential_action: CredentialAction = "preserve"
    connector_id: str = ""
    expected_revision: str = ""
    personal_oauth: PersonalOAuthPrefill | None = None


@dataclass(frozen=True, slots=True)
class PreparePersonalReplacement:
    connector_id: str
    expected_revision: str
    expected_policy_revision: str
    idempotency_key: UUID
    personal_oauth: PersonalOAuthPrefill


@dataclass(frozen=True, slots=True)
class PendingPersonalReplacement(SetupReceipt):
    connector_id: str
    display_name: str
    endpoint_url: str
    expected_revision: str
    expected_policy_revision: str
    review_version: int
    mechanism: ReviewMechanism
    personal_oauth: PersonalOAuthReplacement
    policy: PersonalOAuthConfigurationResponse | None


@dataclass(frozen=True, slots=True)
class PendingDownstreamSetup(SetupReceipt):
    endpoint_url: str
    display_name: str
    capability_description: str
    tool_name_prefix: str
    public_path: str
    authentication: SetupAuthentication
    credential_action: CredentialAction
    connector_id: str
    credential_configured: bool


@dataclass(frozen=True, slots=True)
class PendingPersonalCreation(PendingDownstreamSetup):
    mechanism: ReviewMechanism
    personal_oauth: PersonalOAuthProposal


@dataclass(frozen=True, slots=True)
class PendingDownstreamUpdate(PendingDownstreamSetup):
    review_version: int
    current_endpoint_url: str
    current_authentication: ConcreteAuthentication


@dataclass(frozen=True, slots=True)
class RegisteredDownstreamSetup(SetupReceipt):
    connector_id: str
    authorization_mode: Literal["personal", "shared"]
    installation_id: str = ""
    saved_policy_revision: str = ""
    mechanism: ReviewMechanism | None = None


@dataclass(frozen=True, slots=True)
class ClosedDownstreamSetup(SetupReceipt):
    reason: Literal["expired", "cancelled", "deleted", "configuration_changed"]
    mechanism: ReviewMechanism | None = None


type DownstreamSetupResult = PendingDownstreamSetup | PendingPersonalReplacement | RegisteredDownstreamSetup | ClosedDownstreamSetup | SetupFailure


class DownstreamSetupConflict(Exception):
    pass
