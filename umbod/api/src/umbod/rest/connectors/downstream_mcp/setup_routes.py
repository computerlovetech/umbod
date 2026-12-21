from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from pydantic import ConfigDict, Field

from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewMechanism
from umbod.core.connectors.downstream_mcp.personal.oauth.proposal import PersonalOAuthProposal, PersonalOAuthReplacement
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthConfigurationResponse
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupResult, DownstreamSetupService, PendingDownstreamSetup,
    PendingDownstreamUpdate, PendingPersonalCreation, PendingPersonalReplacement, RegisteredDownstreamSetup, ReviewVersion,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import ConcreteAuthentication, CredentialAction, SetupAuthentication
from umbod.proxies import Model
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .personal_validation import require_personal_configuration_available


class PendingFields(Model):
    status: Literal["waiting_for_user"]
    setup_id: UUID
    connector_id: str
    credential_action: CredentialAction
    credential_configured: bool
    endpoint_url: str
    display_name: str
    capability_description: str
    tool_name_prefix: str
    public_path: str
    expires_at: datetime


class PendingCreation(PendingFields):
    operation: Literal["create"]
    authentication: SetupAuthentication


class PersonalReference(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    setup_id: UUID
    mechanism: ReviewMechanism


class PersonalCreation(PendingCreation, PersonalReference):
    connector_id: Literal[""]
    credential_action: Literal["preserve"]
    credential_configured: Literal[False]
    personal_oauth: PersonalOAuthProposal


class PendingUpdate(PendingFields):
    operation: Literal["configure"]
    authentication: ConcreteAuthentication
    review_version: ReviewVersion
    current_endpoint_url: str
    current_authentication: ConcreteAuthentication


type PendingReview = Annotated[PendingCreation | PendingUpdate, Field(discriminator="operation")]


class Registered(Model):
    status: Literal["registered"]
    connector_id: str
    authorization_mode: Literal["personal", "shared"]


class ClosedReview(Model):
    status: Literal["needs_attention"]
    reason: Literal["expired", "cancelled", "deleted", "configuration_changed"]


class PersonalReplacement(PersonalReference):
    status: Literal["waiting_for_user"]
    operation: Literal["configure"]
    expires_at: datetime
    connector_id: str
    display_name: str
    endpoint_url: str
    expected_revision: str
    expected_policy_revision: str
    review_version: Literal[0]
    policy: PersonalOAuthConfigurationResponse
    personal_oauth: PersonalOAuthReplacement


class PersonalRegistration(PersonalReference, Registered):
    authorization_mode: Literal["personal"]


class PersonalClosure(PersonalReference, ClosedReview):
    pass


LegacyReview = Annotated[PendingReview | Registered | ClosedReview, Field(discriminator="status")]
PersonalPending = Annotated[PersonalCreation | PersonalReplacement, Field(discriminator="operation")]
PersonalReview = Annotated[PersonalPending | PersonalRegistration | PersonalClosure, Field(discriminator="status")]
Review = PersonalReview | LegacyReview


def get_downstream_setup_service(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DownstreamSetupService:
    return DownstreamSetupService(
        factories.persistence_runtime.database, clock=utc_now, cipher=factories.connector_ciphers.downstream_mcp,
    )


SetupAccess = Annotated[DownstreamSetupService, Depends(get_downstream_setup_service)]


def human_review(result: DownstreamSetupResult, factories: ConnectorApiDependencyFactories) -> Review:
    if isinstance(result, PendingPersonalReplacement):
        require_personal_configuration_available(factories)
        if result.policy is None:
            raise setup_unavailable()
        return PersonalReplacement(
            status="waiting_for_user", operation="configure", setup_id=result.setup_id, expires_at=result.expires_at,
            mechanism=result.mechanism, connector_id=result.connector_id, display_name=result.display_name,
            endpoint_url=result.endpoint_url, expected_revision=result.expected_revision,
            expected_policy_revision=result.expected_policy_revision, review_version=result.review_version,
            policy=result.policy, personal_oauth=result.personal_oauth,
        )
    return review(result)


def review(result: DownstreamSetupResult) -> Review:
    if isinstance(result, PendingDownstreamSetup):
        fields = dict(
            status="waiting_for_user", setup_id=result.setup_id, endpoint_url=result.endpoint_url,
            display_name=result.display_name, expires_at=result.expires_at,
            capability_description=result.capability_description, tool_name_prefix=result.tool_name_prefix,
            public_path=result.public_path,
            connector_id=result.connector_id, authentication=result.authentication,
            credential_action=result.credential_action, credential_configured=result.credential_configured,
        )
        if isinstance(result, PendingDownstreamUpdate):
            return PendingUpdate(
                **fields, operation="configure", review_version=result.review_version,
                current_endpoint_url=result.current_endpoint_url, current_authentication=result.current_authentication,
            )
        if isinstance(result, PendingPersonalCreation):
            return PersonalCreation(
                **fields, operation="create", mechanism=result.mechanism, personal_oauth=result.personal_oauth,
            )
        return PendingCreation(**fields, operation="create")
    if isinstance(result, RegisteredDownstreamSetup):
        if result.mechanism:
            return PersonalRegistration(
                status="registered", setup_id=result.setup_id, mechanism=result.mechanism,
                connector_id=result.connector_id, authorization_mode=result.authorization_mode,
            )
        return Registered(status="registered", connector_id=result.connector_id, authorization_mode=result.authorization_mode)
    if isinstance(result, ClosedDownstreamSetup):
        if result.mechanism:
            return PersonalClosure(
                status="needs_attention", setup_id=result.setup_id, mechanism=result.mechanism, reason=result.reason,
            )
        return ClosedReview(status="needs_attention", reason=result.reason)
    if isinstance(result, PendingPersonalReplacement):
        raise setup_not_found()
    if result.code == "not_found":
        raise setup_not_found()
    if result.code == "write_unconfirmed":
        raise setup_write_unconfirmed()
    raise setup_unavailable()
