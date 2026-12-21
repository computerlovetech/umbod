import json
from dataclasses import dataclass

from fastmcp.server.dependencies import get_access_token, get_server
from mcp.shared.exceptions import MCPError
from mcp.types import InputRequiredResult

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.connector_deletion import DeletableKind, DeletionRejected, PreparedConnectorDeletion
from umbod.core.administrator.deletion_reviews import Attempt, Review, ReviewActor, ReviewDecision, consequences
from umbod.core.administrator.human_interaction import Fresh, Mechanism, Recovered, Requirement, Started
from umbod.core.callers import CallerSnapshot, DeclaredIssuer, SubjectIdentity
from umbod.mcp.auth.caller import verified_author_context
from umbod.mcp.elicitation import ConfirmationOperation, ConfirmationUnavailable
from umbod.mcp.elicitation.protocol import BooleanConfirmation, ConfirmationCall, FormResponse, VerifiedResponse
from umbod.mcp.responses.progress import operation_started

from .services import ConnectorDeletionServices


_CONFIRMATION = ConfirmationOperation(
    tool_name="admin_apply", purpose="admin_delete_connector:v1",
    request_key="admin_delete_connector_approval", nonce_prefix="admin-delete-connector",
)
_DECISIONS = {
    FormResponse.ACCEPT: ReviewDecision.APPROVE,
    FormResponse.CANCEL: ReviewDecision.CANCEL,
    FormResponse.DECLINE: ReviewDecision.DECLINE,
    FormResponse.INVALID: ReviewDecision.INVALID,
}


def native_eligibility(call: ConfirmationCall) -> bool:
    try:
        session = call.context.session
    except RuntimeError:
        return False
    capabilities = session.client_capabilities
    if capabilities is None or capabilities.elicitation is None:
        return False
    elicitation = capabilities.elicitation
    form = elicitation.form is not None
    if call.context._is_modern_protocol():
        return form
    legacy_form = form or not elicitation.model_fields_set
    return legacy_form and session.can_send_request is True


def _prompt(attempt: Attempt) -> str:
    target = attempt.target
    label = json.dumps(target.display_name, ensure_ascii=True)
    identifier = json.dumps(target.connector_id, ensure_ascii=True)
    state = "published" if target.published else "unpublished"
    return (
        f"Permanently delete the {state} {target.connector_kind} connector {label} (ID {identifier}) from Umbod? "
        + " ".join(consequences(target))
        + f" Review ID: {attempt.interaction_id}."
    )


@dataclass(frozen=True, slots=True)
class InvalidContinuation:
    pass


@dataclass(frozen=True, slots=True)
class Unconfirmed:
    attempt: Attempt


type Delivery = Review | InputRequiredResult | InvalidContinuation | Unconfirmed


@dataclass(frozen=True, slots=True)
class DeletionInteraction:
    services: ConnectorDeletionServices
    caller: CallerSnapshot
    actor: ReviewActor
    client_id: str
    call: ConfirmationCall

    @classmethod
    def current(cls, services: ConnectorDeletionServices, principal: AdministratorPrincipal) -> "DeletionInteraction":
        caller = services.confirmation.caller(principal)
        call = ConfirmationCall.current()
        token = get_access_token()
        if not call.is_direct(_CONFIRMATION) or token is None:
            raise ConfirmationUnavailable()
        client_id = services.delivery.client_id(call.context)
        if not client_id.strip():
            raise ConfirmationUnavailable()
        subject = verified_author_context(get_server().auth, token).subject
        if not isinstance(subject, SubjectIdentity) or not isinstance(subject.issuer, DeclaredIssuer) or not subject.issuer.value.strip():
            raise ConfirmationUnavailable()
        actor = ReviewActor(subject=subject.subject, issuer=subject.issuer.value)
        return cls(services, caller, actor, client_id, call)

    def form_confirmation(self) -> bool:
        return native_eligibility(self.call)

    def embedded_review(self) -> bool:
        return self.services.delivery.embedded_eligible(self.call)

    def browser_review(self) -> bool:
        return self.services.delivery.browser_eligible()

    async def begin(self, kind: DeletableKind, connector_id: str) -> Delivery | DeletionRejected:
        if self.call.is_continuation():
            return await self._resume(kind, connector_id)
        target = await self.services.connectors.prepare(kind, connector_id)
        if isinstance(target, DeletionRejected):
            return target
        result = await self.services.interactions.begin(
            Requirement.CONFIRMATION, _DeletionLifecycle(self, target), self,
        )
        if isinstance(result, (Recovered, Started)):
            return result.value
        raise ConfirmationUnavailable()

    async def _resume(self, kind: DeletableKind, connector_id: str) -> Delivery:
        challenge = self.call.request_state
        if not self.call.context._is_modern_protocol() or not challenge:
            return InvalidContinuation()
        attempt = await self.services.reviews.native(challenge, self.actor, self.client_id)
        if attempt is None or attempt.mechanism is not Mechanism.FORM_CONFIRMATION:
            return InvalidContinuation()
        target = attempt.target
        if (kind, connector_id) != (target.connector_kind, target.connector_id):
            return InvalidContinuation()
        if attempt.review.status != "pending":
            return attempt.review
        verified = self.services.confirmation.transport.verify_modern(
            self.caller, target, _CONFIRMATION, self.client_id, self.call,
        )
        if not isinstance(verified, VerifiedResponse):
            return InvalidContinuation()
        return await self.decide(attempt, verified)

    async def decide(self, attempt: Attempt, response: ReviewDecision | VerifiedResponse) -> Review | Unconfirmed:
        def authorized_decision() -> ReviewDecision:
            decision = _DECISIONS[response.answer] if isinstance(response, VerifiedResponse) else response
            if decision is ReviewDecision.APPROVE:
                current_client = self.services.delivery.client_id(self.call.context)
                if current_client != self.client_id or not self.services.confirmation.reauthorize(self.caller):
                    return ReviewDecision.INVALID
            return decision

        if isinstance(response, VerifiedResponse):
            operation_started()
            review = await self.services.reviews.decide_modern(
                attempt, self.call.request_state or "", self.actor, self.client_id, response.consumption, authorized_decision,
            )
        else:
            decision = authorized_decision()
            if decision is ReviewDecision.APPROVE:
                operation_started()
            review = await self.services.reviews.decide_native(attempt, decision)
        return review if review is not None else Unconfirmed(attempt)


@dataclass(frozen=True, slots=True)
class _DeletionLifecycle:
    interaction: DeletionInteraction
    target: PreparedConnectorDeletion

    async def recover(self) -> Recovered[Delivery] | Fresh:
        interaction = self.interaction
        attempt = await interaction.services.reviews.pending(self.target, interaction.actor, interaction.client_id)
        return Recovered(attempt.review) if attempt is not None else Fresh()

    async def start(self, mechanism: Mechanism) -> Delivery:
        interaction = self.interaction
        confirmation = interaction.services.confirmation.transport
        modern = mechanism is Mechanism.FORM_CONFIRMATION and interaction.call.context._is_modern_protocol()
        challenge = confirmation.challenge(interaction.caller, self.target, _CONFIRMATION, interaction.client_id) if modern else ""
        reservation = await interaction.services.reviews.reserve(
            self.target, interaction.actor, interaction.client_id, mechanism, challenge,
        )
        attempt = reservation.attempt
        if not reservation.created or mechanism is not Mechanism.FORM_CONFIRMATION:
            return attempt.review
        prompt = _prompt(attempt)
        if modern:
            return confirmation.request_modern(challenge, _CONFIRMATION, prompt).input_required
        try:
            answer = await confirmation.confirm_legacy(interaction.call.context, prompt, BooleanConfirmation)
        except ValueError:
            return await interaction.decide(attempt, ReviewDecision.INVALID)
        except (ConfirmationUnavailable, MCPError, TimeoutError):
            return await interaction.decide(attempt, ReviewDecision.INDETERMINATE)
        return await interaction.decide(attempt, _DECISIONS[answer])
