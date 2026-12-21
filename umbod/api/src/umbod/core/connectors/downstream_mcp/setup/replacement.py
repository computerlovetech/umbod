from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from pydantic import MISSING, TypeAdapter, ValidationError

from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.downstream_setup_schema import (
    SETUP_ID, SETUPS, ReplacementIntent, ReplacementProposal, ReviewRow,
)
from umbod.core.connectors.setup import SetupFailure, utc_now
from umbod.core.connectors.setup_queries import find_setup
from umbod.core.persistence import DatabaseSession

from ..models import OAuthConnectorDefinition
from ..personal.oauth.configuration import (
    PersonalOAuthConfiguration, PersonalOAuthConfigurationConflict, PersonalOAuthConfigurationUnavailable,
)
from ..personal.oauth.metadata import MetadataEndpoint
from ..personal.oauth.proposal import PersonalOAuthReplacement
from ..personal.oauth.setup.state import PersonalOAuthConfigurationResponse
from ..setup_identity import ReviewedReplacement
from .inspection import snapshot_in_session
from .models import DownstreamSetupConflict, PendingPersonalReplacement, safe_review_endpoint

_DISCOVERY_ENDPOINT = TypeAdapter(MetadataEndpoint)


async def _target(session: DatabaseSession, intent: ReplacementIntent) -> OAuthConnectorDefinition | SetupFailure:
    snapshot = await snapshot_in_session(session, intent.connector_id)
    if isinstance(snapshot, SetupFailure):
        return snapshot
    definition = snapshot.definition
    if (
        snapshot.revision != intent.expected_revision or not isinstance(definition, OAuthConnectorDefinition)
        or not definition.is_personal or not safe_review_endpoint(definition.endpoint_url)
    ):
        return SetupFailure("ineligible")
    try:
        _DISCOVERY_ENDPOINT.validate_python(definition.endpoint_url)
    except ValidationError:
        return SetupFailure("ineligible")
    return definition


@dataclass(frozen=True, slots=True)
class ReplacementReview:
    proposal: ReplacementProposal
    definition: OAuthConnectorDefinition
    policy: PersonalOAuthConfigurationResponse

    def pending(self, row: ReviewRow, *, human: bool) -> PendingPersonalReplacement:
        review = row.record.personal_review
        if review is MISSING:
            raise DownstreamSetupConflict
        return PendingPersonalReplacement(
            UUID(row.setup_id), datetime.fromtimestamp(row.record.expires_at, UTC), self.proposal.connector_id,
            self.definition.display_name, self.definition.endpoint_url, self.proposal.expected_revision,
            self.proposal.expected_policy_revision, 0, review.mechanism,
            PersonalOAuthReplacement(prefill=self.proposal.personal_oauth), self.policy if human else None,
        )


async def replacement_review(
    session: DatabaseSession, cipher: TextCipher | MISSING, intent: ReplacementIntent,
) -> ReplacementReview | SetupFailure:
    from ..stores.personal_oauth_configurations import personal_review_policy_in_session

    if cipher is MISSING:
        return SetupFailure("unavailable")
    definition = await _target(session, intent)
    if isinstance(definition, SetupFailure):
        return definition
    try:
        installation_id, policy = await personal_review_policy_in_session(
            session, cipher, intent.connector_id, expected_policy_revision=intent.expected_policy_revision,
            assign_identity=not isinstance(intent, ReplacementProposal),
        )
    except PersonalOAuthConfigurationConflict:
        return SetupFailure("ineligible")
    except PersonalOAuthConfigurationUnavailable:
        return SetupFailure("unavailable")
    if isinstance(intent, ReplacementProposal):
        if str(intent.installation_id) != installation_id:
            return SetupFailure("ineligible")
        proposal = intent
    else:
        proposal = ReplacementProposal(**intent.model_dump(), installation_id=installation_id)
    return ReplacementReview(proposal, definition, policy)


async def active_replacement(
    session: DatabaseSession, review: ReviewedReplacement, current: PersonalOAuthConfiguration,
) -> ReviewRow:
    row = await find_setup(session, SETUPS, SETUP_ID, review.setup_id)
    if not row or not isinstance(row.record.state, ReplacementProposal):
        raise DownstreamSetupConflict
    proposal = row.record.state
    binding = row.record.personal_review
    if (
        binding is MISSING or not binding.accepts(review.actor) or review.review_version != 0
        or proposal.connector_id != current.connector_id or str(proposal.installation_id) != current.installation_id
        or proposal.expected_policy_revision != current.policy.revision
        or proposal.expected_revision != review.expected_revision or int(utc_now().timestamp()) >= row.record.expires_at
    ):
        raise DownstreamSetupConflict
    if isinstance(await _target(session, proposal), SetupFailure):
        raise DownstreamSetupConflict
    return row
