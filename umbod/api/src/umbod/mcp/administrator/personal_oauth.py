from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field

from umbod.core.connectors.downstream_mcp.models import OAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import AvailableOutcome, SetupOutcome
from umbod.core.connectors.downstream_mcp.personal.oauth.failures import OAuthFailureReason, OAuthFailureStage
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import (
    PersonalOAuthSetupConflict, PersonalOAuthSnapshot, SetupScopeMismatch, SetupState, SetupUnavailable, SetupValidated,
)
from umbod.mcp.connector_setup_base import SetupContract


_AuthMethod = Literal["client_secret_basic", "client_secret_post"]
_Revision = Annotated[str, Field(min_length=1, max_length=128)]


class DynamicPublic(SetupContract):
    kind: Literal["dynamic_public"]
    approved_issuers: tuple[str, ...]


class DynamicConfidential(SetupContract):
    kind: Literal["dynamic_confidential"]
    approved_issuers: tuple[str, ...]
    token_endpoint_auth_method: _AuthMethod


class PreconfiguredPublic(SetupContract):
    kind: Literal["preconfigured_public"]
    issuer_url: str


class PreconfiguredConfidential(SetupContract):
    kind: Literal["preconfigured_confidential"]
    issuer_url: str
    token_endpoint_auth_method: _AuthMethod
    client_secret_configured: Literal[True]


class OAuthPolicy(SetupContract):
    revision: _Revision
    requested_scopes: tuple[str, ...]
    client: Annotated[
        DynamicPublic | DynamicConfidential | PreconfiguredPublic | PreconfiguredConfidential, Field(discriminator="kind"),
    ]


class Required(SetupContract):
    status: Literal["required"]


class InProgress(SetupContract):
    status: Literal["in_progress"]
    operation: Literal["discovery", "validation"]
    lease_expires_at: datetime


class Discovery(SetupContract):
    issuer_url: str
    available_scopes: tuple[str, ...]
    registration_mode: Literal["dynamic_public", "dynamic_confidential", "preconfigured_public", "preconfigured_confidential"]


class Discovered(SetupContract):
    status: Literal["discovered"]
    checked_at: datetime
    discovery: Discovery


class Validated(SetupContract):
    status: Literal["validated"]
    checked_at: datetime
    discovery: Discovery
    returned_scopes: tuple[str, ...]
    scope_source: Literal["registration", "not_returned", "not_checked"]


class ScopeMismatch(SetupContract):
    status: Literal["scope_mismatch"]
    checked_at: datetime
    discovery: Discovery
    returned_scopes: tuple[str, ...]


class Failed(SetupContract):
    status: Literal["failed"]
    checked_at: datetime
    stage: OAuthFailureStage
    reason: OAuthFailureReason | Literal["unsupported"]


_Evidence = Annotated[Required | InProgress | Discovered | Validated | ScopeMismatch | Failed, Field(discriminator="status")]


class OAuthSetup(SetupContract):
    revision: _Revision
    policy_revision: _Revision
    redirect_uri: str
    state: _Evidence


_Action = Literal["review_publication", "check_connector_setup", "inspect_later", "review_configuration", "retry_check"]
_ACTIONS: dict[AvailableOutcome, _Action] = {
    "ready": "review_publication",
    "required": "check_connector_setup",
    "in_progress": "inspect_later",
    "changes_required": "review_configuration",
    "failed": "retry_check",
}


class CurrentOAuth(SetupContract):
    observation: Literal["current"]
    outcome: AvailableOutcome
    next_action: _Action
    setup: OAuthSetup


class CurrentWithoutCallback(SetupContract):
    observation: Literal["current"]
    outcome: Literal["unavailable"]
    next_action: Literal["resolve_deployment"]


class UnconfirmedOAuth(SetupContract):
    observation: Literal["unknown", "unavailable", "superseded"]
    next_action: Literal["inspect_again"]


OAuthObservation = CurrentOAuth | CurrentWithoutCallback | UnconfirmedOAuth


class AvailableOAuth(SetupContract):
    policy: OAuthPolicy
    setup: OAuthSetup
    outcome: AvailableOutcome
    next_action: _Action
    guidance: str


class CallbackUnavailable(SetupContract):
    policy: OAuthPolicy
    outcome: Literal["unavailable"] = "unavailable"
    next_action: Literal["resolve_deployment"] = "resolve_deployment"
    guidance: str = "Configure the workspace OAuth callback before checking setup."


OAuthOverview = Annotated[AvailableOAuth | CallbackUnavailable, Field(discriminator="outcome")]


class UnavailableOAuthRead(SetupContract):
    outcome: Literal["unavailable"] = "unavailable"
    next_action: Literal["inspect_again"] = "inspect_again"


@dataclass(frozen=True)
class PresentedOAuth:
    definition: OAuthConnectorDefinition
    overview: OAuthOverview
    installation_id: str = ""


def _evidence(state: SetupState) -> _Evidence:
    if isinstance(state, (SetupValidated, SetupScopeMismatch)):
        discovery = Discovery.model_validate(state.result.discovery, from_attributes=True)
        if isinstance(state, SetupValidated):
            return Validated(
                status=state.status, checked_at=state.checked_at, discovery=discovery,
                returned_scopes=state.result.returned_scopes, scope_source=state.result.scope_source,
            )
        return ScopeMismatch(
            status=state.status, checked_at=state.checked_at, discovery=discovery,
            returned_scopes=state.result.returned_scopes,
        )
    return {
        "required": Required, "in_progress": InProgress, "discovered": Discovered, "failed": Failed,
    }[state.status].model_validate(state, from_attributes=True)


def _guidance(policy: OAuthPolicy, state: _Evidence, outcome: AvailableOutcome) -> str:
    if isinstance(state, ScopeMismatch) or isinstance(state, Failed) and state.reason == "scope_mismatch":
        return "Reconcile requested and returned scopes in Edit before checking again."
    if isinstance(state, Discovered) or isinstance(state, Failed) and state.reason == "issuer_mismatch":
        if isinstance(policy.client, (DynamicPublic, DynamicConfidential)):
            return "Rediscover the issuer in Edit and explicitly accept it only after verifying it."
        return "Compare the discovered issuer with the configured issuer and correct the client settings in Edit."
    return {
        "ready": "Review publication separately. OAuth setup does not publish or sign anyone in.",
        "required": "Check setup using setup.personal_oauth.setup.revision from read_connector_configuration.",
        "in_progress": "Inspect again after the current check finishes.",
        "changes_required": "Review the failure reason and correct the OAuth settings in Edit.",
        "failed": "Resolve the provider failure before retrying with the current setup revision.",
    }[outcome]


async def present_oauth(snapshot: PersonalOAuthSnapshot, outcome: SetupOutcome) -> PresentedOAuth:
    definition, setup = snapshot.definition, snapshot.setup
    if not definition.is_personal or snapshot.policy.connector_id != definition.connector_id:
        raise PersonalOAuthSetupConflict("Personal OAuth configuration changed")
    policy = OAuthPolicy.model_validate(snapshot.policy, from_attributes=True)
    if isinstance(setup, SetupUnavailable):
        return PresentedOAuth(definition, CallbackUnavailable(policy=policy), snapshot.installation_id)
    if outcome == "unavailable" or setup.connector_id != definition.connector_id or setup.policy_revision != policy.revision:
        raise PersonalOAuthSetupConflict("Personal OAuth setup changed")
    evidence = OAuthSetup(
        revision=setup.revision, policy_revision=setup.policy_revision, redirect_uri=setup.redirect_uri,
        state=_evidence(setup.state),
    )
    return PresentedOAuth(definition, AvailableOAuth(
        policy=policy, setup=evidence, outcome=outcome, next_action=_ACTIONS[outcome],
        guidance=_guidance(policy, evidence.state, outcome),
    ), snapshot.installation_id)
