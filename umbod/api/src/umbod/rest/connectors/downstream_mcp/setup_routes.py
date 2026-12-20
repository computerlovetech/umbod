from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from pydantic import Field

from umbod.core.connectors.setup import utc_now
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupResult, DownstreamSetupService, PendingDownstreamSetup,
    PendingDownstreamUpdate, RegisteredDownstreamSetup, ReviewVersion,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import ConcreteAuthentication, CredentialAction, SetupAuthentication
from umbod.proxies import Model
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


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


Review = Annotated[PendingReview | Registered | ClosedReview, Field(discriminator="status")]


def get_downstream_setup_service(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DownstreamSetupService:
    return DownstreamSetupService(factories.persistence_runtime.database, clock=utc_now)


SetupAccess = Annotated[DownstreamSetupService, Depends(get_downstream_setup_service)]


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
        return PendingCreation(**fields, operation="create")
    if isinstance(result, RegisteredDownstreamSetup):
        return Registered(status="registered", connector_id=result.connector_id, authorization_mode=result.authorization_mode)
    if isinstance(result, ClosedDownstreamSetup):
        return ClosedReview(status="needs_attention", reason=result.reason)
    if result.code == "not_found":
        raise setup_not_found()
    if result.code == "write_unconfirmed":
        raise setup_write_unconfirmed()
    raise setup_unavailable()
