from collections.abc import Callable
from dataclasses import dataclass

from fastmcp import Context
from fastmcp.server.dependencies import get_access_token, get_server
from mcp.shared.exceptions import MCPError
from mcp.types import InputRequiredResult

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.connectors.deletion import DeletionRejected
from umbod.core.administrator.action_reviews import ActionReview, Attempt, Reservation, ReviewActor, ReviewDecision
from umbod.core.administrator.action_reviews.models import PreparedAction
from umbod.core.administrator.human_interaction import Fresh, Mechanism, Recovered, Requirement, Started
from umbod.core.callers import CallerSnapshot, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.downstream_mcp.adapters.identity import machine_identity
from umbod.core.connectors.portable.managed.binding_deletion import BindingFailure
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorDeletionUnconfirmed
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection
from umbod.core.groups import GroupDeletionRejection
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.skills.deletion import SourceDeletionFailure
from umbod.core.system_settings.provider_group_mappings import EffectiveProviderGroupMappings, ProviderGroupMappingsRevisionConflict
from umbod.mcp.auth.caller import verified_author_context
from umbod.mcp.elicitation import ConfirmationUnavailable
from umbod.mcp.elicitation.protocol import BooleanConfirmation, ConfirmationCall, FormResponse, VerifiedResponse
from umbod.mcp.responses.progress import operation_started

from .deletion_targets import DeleteSource, DeletionRequest, binding, prompt
from .review_delivery import ReviewPresentation
from .services import AdministratorServices, DeletionServices


REVIEW_FAILURES = (
    ManagedCatalogUnavailable, ManagedConnectorDeletionUnconfirmed, PinnedPortableSourceUnavailable,
    PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
)
_DECISIONS = {
    FormResponse.ACCEPT: ReviewDecision.APPROVE,
    FormResponse.CANCEL: ReviewDecision.CANCEL,
    FormResponse.DECLINE: ReviewDecision.DECLINE,
    FormResponse.INVALID: ReviewDecision.INVALID,
}


def _human_credential() -> bool:
    token = get_access_token()
    return token is not None and not machine_identity(token.claims)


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


def review_identity(services: DeletionServices, context: Context) -> tuple[ReviewActor, str]:
    token = get_access_token()
    client_id = services.delivery.client_id(context)
    if token is None or not client_id.strip():
        raise ConfirmationUnavailable()
    subject = verified_author_context(get_server().auth, token).subject
    if not isinstance(subject, SubjectIdentity) or not subject.subject.strip():
        raise ConfirmationUnavailable()
    if not isinstance(subject.issuer, DeclaredIssuer) or not subject.issuer.value.strip():
        raise ConfirmationUnavailable()
    return ReviewActor(subject=subject.subject, issuer=subject.issuer.value), client_id


@dataclass(frozen=True, slots=True)
class InvalidContinuation:
    pass


@dataclass(frozen=True, slots=True)
class Unconfirmed:
    attempt: Attempt


type Delivery = (
    ActionReview | InputRequiredResult | InvalidContinuation | Unconfirmed
    | GroupDeletionRejection | NamespaceDeletionRejection | SourceDeletionFailure | BindingFailure
    | ProviderGroupMappingsRevisionConflict | EffectiveProviderGroupMappings
)


@dataclass(frozen=True, slots=True)
class DeletionInteraction:
    services: DeletionServices
    request: DeletionRequest
    caller: CallerSnapshot
    actor: ReviewActor
    client_id: str
    call: ConfirmationCall
    presentation: ReviewPresentation
    require: Callable[[AdministratorPrincipal], None]

    @classmethod
    def current(
        cls, admin: AdministratorServices, principal: AdministratorPrincipal, request: DeletionRequest,
    ) -> "DeletionInteraction":
        services = admin.deletion
        require = admin.skill_sources.require if isinstance(request, DeleteSource) else services.confirmation.access.require
        require(principal)
        caller = services.confirmation.caller(principal)
        call = ConfirmationCall.current()
        if not call.is_direct(request.confirmation):
            raise ConfirmationUnavailable()
        actor, client_id = review_identity(services, call.context)
        presentation = ReviewPresentation(
            services.delivery, request.descriptor, call.context, lambda: _human_credential() and native_eligibility(call),
        )
        return cls(services, request, caller, actor, client_id, call, presentation, require)

    async def begin(self) -> Delivery | DeletionRejected:
        if self.call.is_continuation():
            return await self._resume()
        target = await self.request.prepare(self.services)
        if isinstance(target, (
            BindingFailure, DeletionRejected, GroupDeletionRejection, NamespaceDeletionRejection, SourceDeletionFailure,
            EffectiveProviderGroupMappings, ProviderGroupMappingsRevisionConflict,
        )):
            return target
        result = await self.services.interactions.begin(
            Requirement.CONFIRMATION, _DeletionLifecycle(self, target), self.presentation,
        )
        if isinstance(result, (Recovered, Started)):
            return result.value
        raise ConfirmationUnavailable()

    async def _resume(self) -> Delivery:
        challenge = self.call.request_state
        if not self.call.context._is_modern_protocol() or not challenge or not _human_credential():
            return InvalidContinuation()
        attempt = await self.services.reviews.native(challenge, self.actor, self.client_id)
        if attempt is None or attempt.mechanism is not Mechanism.FORM_CONFIRMATION:
            return InvalidContinuation()
        target = attempt.target
        if not self.request.matches(target):
            return InvalidContinuation()
        if attempt.review.status != "pending":
            return attempt.review
        verified = self.services.confirmation.transport.verify_modern(
            self.caller, binding(target), self.request.confirmation, self.client_id, self.call,
        )
        if not isinstance(verified, VerifiedResponse):
            return InvalidContinuation()
        return await self.decide(attempt, verified)

    async def decide(
        self, attempt: Attempt, response: ReviewDecision | VerifiedResponse,
    ) -> ActionReview | Unconfirmed | InvalidContinuation:
        if not _human_credential():
            return InvalidContinuation()
        try:
            review = await self._record_decision(attempt, response)
        except REVIEW_FAILURES:
            return Unconfirmed(attempt)
        return review if review is not None else Unconfirmed(attempt)

    async def _record_decision(self, attempt: Attempt, response: ReviewDecision | VerifiedResponse) -> ActionReview | None:
        def authorized_decision() -> ReviewDecision:
            decision = _DECISIONS[response.answer] if isinstance(response, VerifiedResponse) else response
            if decision is ReviewDecision.APPROVE:
                current_client = self.services.delivery.client_id(self.call.context)
                current = self.services.confirmation.reauthorize(self.caller)
                if current_client != self.client_id or current is False:
                    return ReviewDecision.INVALID
                self.require(current)
            return decision

        if isinstance(response, VerifiedResponse):
            operation_started()
            return await self.services.reviews.decide_modern(
                attempt, self.call.request_state or "", self.actor, self.client_id, response.consumption, authorized_decision,
            )
        decision = authorized_decision()
        if decision is ReviewDecision.APPROVE:
            operation_started()
        return await self.services.reviews.decide_native(attempt, decision)


@dataclass(frozen=True, slots=True)
class _DeletionLifecycle:
    interaction: DeletionInteraction
    target: PreparedAction

    async def recover(self) -> Recovered[Delivery] | Fresh:
        interaction = self.interaction
        attempt = await interaction.services.reviews.pending(self.target, interaction.actor, interaction.client_id)
        return Recovered(attempt.review) if attempt is not None else Fresh()

    async def start(self, mechanism: Mechanism) -> Delivery:
        interaction = self.interaction
        confirmation = interaction.services.confirmation.transport
        modern = mechanism is Mechanism.FORM_CONFIRMATION and interaction.call.context._is_modern_protocol()
        challenge = confirmation.challenge(
            interaction.caller, binding(self.target), interaction.request.confirmation, interaction.client_id,
        ) if modern else ""
        reservation = await interaction.services.reviews.reserve(
            self.target, interaction.actor, interaction.client_id, mechanism, challenge,
        )
        if not isinstance(reservation, Reservation):
            return reservation
        attempt = reservation.attempt
        if not reservation.created or mechanism is not Mechanism.FORM_CONFIRMATION:
            return attempt.review
        message = prompt(attempt)
        if modern:
            return confirmation.request_modern(challenge, interaction.request.confirmation, message).input_required
        try:
            answer = await confirmation.confirm_legacy(interaction.call.context, message, BooleanConfirmation)
        except ValueError:
            return await interaction.decide(attempt, ReviewDecision.INVALID)
        except (ConfirmationUnavailable, MCPError, TimeoutError):
            return await interaction.decide(attempt, ReviewDecision.INDETERMINATE)
        return await interaction.decide(attempt, _DECISIONS[answer])
