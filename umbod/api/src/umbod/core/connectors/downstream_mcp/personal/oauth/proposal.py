from ipaddress import ip_address
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import MISSING, AfterValidator, ConfigDict, Field

from umbod.core.connectors.portable.managed.http_authentication import canonical_http_origin
from umbod.core.network import validate_public_address
from umbod.proxies import Model

from .configuration import OAuthIssuer, OAuthScopes


class _ProposalModel(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _public_issuer(value: str) -> str:
    host = urlsplit(value).hostname
    if not host or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Expected a public OAuth issuer")
    try:
        address = ip_address(host)
    except ValueError:
        canonical_http_origin(f"https://{host}")
    else:
        validate_public_address(str(address))
    return value


PublicIssuer = Annotated[OAuthIssuer, AfterValidator(_public_issuer)]
ProposedIssuers = Annotated[tuple[PublicIssuer, ...], Field(max_length=1)]
ConfidentialMethod = Literal["client_secret_basic", "client_secret_post"]
SupportedMethod = Literal["none", "client_secret_basic", "client_secret_post"]


class DynamicPublicPrefill(_ProposalModel):
    kind: Literal["dynamic_public"]
    approved_issuers: ProposedIssuers | MISSING = MISSING


class DynamicConfidentialPrefill(_ProposalModel):
    kind: Literal["dynamic_confidential"]
    approved_issuers: ProposedIssuers | MISSING = MISSING
    token_endpoint_auth_method: ConfidentialMethod | MISSING = MISSING


class PreconfiguredPublicPrefill(_ProposalModel):
    kind: Literal["preconfigured_public"]
    issuer_url: PublicIssuer | MISSING = MISSING


class PreconfiguredConfidentialPrefill(_ProposalModel):
    kind: Literal["preconfigured_confidential"]
    issuer_url: PublicIssuer | MISSING = MISSING
    token_endpoint_auth_method: ConfidentialMethod | MISSING = MISSING


ClientPrefill = Annotated[
    DynamicPublicPrefill | DynamicConfidentialPrefill | PreconfiguredPublicPrefill | PreconfiguredConfidentialPrefill,
    Field(discriminator="kind"),
]


class PersonalOAuthPrefill(_ProposalModel):
    requested_scopes: OAuthScopes | MISSING = MISSING
    client: ClientPrefill | MISSING = MISSING


class ManualHint(_ProposalModel):
    kind: Literal["manual_required"] = "manual_required"
    reason: Literal["missing_endpoint", "unsupported", "unavailable", "invalid_response"]


class IssuerSelectionHint(_ProposalModel):
    kind: Literal["issuer_selection_required"]
    endpoint_url: PublicIssuer
    issuer_urls: tuple[PublicIssuer, ...] = Field(min_length=2, max_length=16)


class UnavailableSuggestion(_ProposalModel):
    kind: Literal["unavailable"]


class PublicSuggestion(_ProposalModel):
    kind: Literal["dynamic_public"]


class ConfidentialSuggestion(_ProposalModel):
    kind: Literal["dynamic_confidential"]
    token_endpoint_auth_method: ConfidentialMethod


class DiscoveredHint(_ProposalModel):
    kind: Literal["discovered"]
    endpoint_url: PublicIssuer
    issuer_url: PublicIssuer
    available_scopes: OAuthScopes
    scope_source: Literal["resource", "authorization_server", "unavailable"]
    automatic_registration: Literal["available", "unavailable"]
    automatic_client: UnavailableSuggestion | PublicSuggestion | ConfidentialSuggestion = Field(discriminator="kind")
    token_endpoint_auth_methods: tuple[SupportedMethod, ...] = Field(max_length=16)


PersonalOAuthHint = Annotated[ManualHint | IssuerSelectionHint | DiscoveredHint, Field(discriminator="kind")]


class _NoDiscovery(_ProposalModel):
    kind: Literal["manual_required"] = "manual_required"
    reason: Literal["not_requested"] = "not_requested"


class PersonalOAuthReplacement(_ProposalModel):
    prefill: PersonalOAuthPrefill
    metadata: _NoDiscovery = _NoDiscovery()
    impact: Literal["replacement_unpublishes_and_requires_reauthorization"] = "replacement_unpublishes_and_requires_reauthorization"


class PersonalOAuthProposal(_ProposalModel):
    prefill: PersonalOAuthPrefill
    metadata: PersonalOAuthHint
    impact: Literal["new_connector"] = "new_connector"
