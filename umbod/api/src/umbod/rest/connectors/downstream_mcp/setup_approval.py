from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import ConfigDict, Field, SecretStr, TypeAdapter
from starlette.requests import ClientDisconnect

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorConflictError, DownstreamConnectorNotFoundError, DownstreamCredentialMissingError,
)
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries, DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition, EndpointUrl, PublicPath
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupConflict, DownstreamSetupEndpoint, DownstreamSetupName, PendingDownstreamUpdate, RegisteredDownstreamSetup,
    ReprepareDownstreamSetup, ReviewVersion,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import (
    ConcreteAuthentication, CredentialAction, StaticAuthentication, authentication_for,
)
from umbod.core.connectors.setup import SetupFailure
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import json_object
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed

from .dependencies import get_downstream_connector_queries, get_downstream_connector_updater
from .errors import present_downstream_mcp_error, setup_conflict
from .setup_routes import PendingUpdate, Registered, SetupAccess, review

_DEFINITION = TypeAdapter(ConnectorDefinition)
_ENDPOINT = TypeAdapter(DownstreamSetupEndpoint)


class UpdateApproval(Model):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)

    display_name: DownstreamSetupName
    endpoint_url: EndpointUrl
    capability_description: CapabilityDescription
    tool_name_prefix: ToolNamePrefix = Field(max_length=128)
    public_path: PublicPath
    authentication: ConcreteAuthentication
    credential_action: CredentialAction
    bearer_token: SecretStr = Field(repr=False)
    review_version: ReviewVersion = 0

    def reviewed_definition(self, pending: PendingDownstreamUpdate, current: ConnectorDefinition) -> ConnectorDefinition:
        if self.review_version != pending.review_version:
            raise DownstreamSetupConflict
        if self.authentication != pending.authentication or self.credential_action != pending.credential_action:
            raise DownstreamSetupConflict
        token = self.bearer_token.get_secret_value()
        if self.credential_action == "replace":
            if not token.strip() or not token.isprintable():
                raise ValueError("Invalid replacement")
        elif token:
            raise ValueError("Unexpected credential")
        if self.credential_action == "preserve" and self.authentication != authentication_for(current):
            raise DownstreamSetupConflict
        endpoint = self.endpoint_url if self.endpoint_url == current.endpoint_url else _ENDPOINT.validate_python(self.endpoint_url)
        if self.credential_action == "preserve" and current.auth_type != "none" and current.endpoint_url != endpoint:
            raise ValueError("Destination change requires new credentials")
        if endpoint != pending.endpoint_url:
            raise DownstreamSetupConflict
        fields = self.model_dump(exclude={"authentication", "credential_action", "bearer_token", "review_version"})
        fields.update(connector_id=current.connector_id, auth_type=self.authentication.auth_type, endpoint_url=endpoint)
        if isinstance(self.authentication, StaticAuthentication):
            fields["header_type"] = self.authentication.header_type
            if self.authentication.custom_header_name:
                fields["custom_header_name"] = self.authentication.custom_header_name
        return _DEFINITION.validate_python(fields)


async def _submission[Submission: Model](request: Request, model: type[Submission]) -> Submission:
    try:
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ValueError("Expected JSON")
        body = await json_object(request, 131072, too_large_code="invalid_downstream_setup")
        return model.model_validate(body)
    except (ClientDisconnect, RecursionError, ValueError):
        raise HTTPException(422, detail={"code": "invalid_downstream_setup"}) from None


async def reprepare_downstream_update(identifier: UUID, request: Request, setup: SetupAccess) -> PendingUpdate:
    correction = await _submission(request, ReprepareDownstreamSetup)
    result = await setup.reprepare(identifier, correction)
    if isinstance(result, SetupFailure) and result.code == "configuration_failed":
        raise HTTPException(422, detail={"code": "invalid_downstream_setup"})
    if isinstance(result, SetupFailure) and result.code == "ineligible":
        raise setup_conflict()
    response = review(result)
    if not isinstance(response, PendingUpdate):
        raise setup_conflict()
    return response


async def approve_downstream_update(
    identifier: UUID, request: Request, setup: SetupAccess,
    queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)],
    updater: Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)],
) -> Registered:
    pending = await setup.browser_review(identifier)
    if isinstance(pending, SetupFailure):
        raise setup_not_found() if pending.code == "not_found" else setup_unavailable()
    if isinstance(pending, RegisteredDownstreamSetup):
        return Registered(status="registered", connector_id=pending.connector_id, authorization_mode=pending.authorization_mode)
    if not isinstance(pending, PendingDownstreamUpdate):
        raise setup_conflict()
    try:
        approval = await _submission(request, UpdateApproval)
        current = await queries.get(pending.connector_id)
        definition = approval.reviewed_definition(pending, current)
        await updater.update(
            current, definition, approval.bearer_token.get_secret_value(), setup_id=identifier,
            review_version=approval.review_version,
        )
    except (DownstreamConnectorValidationError, DownstreamCredentialMissingError) as error:
        raise present_downstream_mcp_error(error) from None
    except (PersistenceBusyError, PersistenceDecodingError):
        raise setup_unavailable() from None
    except PersistenceOperationError:
        raise setup_write_unconfirmed() from None
    except (DownstreamSetupConflict, DownstreamConnectorNotFoundError, DownstreamConnectorConflictError):
        raise setup_conflict() from None
    except ValueError:
        raise HTTPException(422, detail={"code": "invalid_downstream_setup"}) from None
    return Registered(status="registered", connector_id=pending.connector_id, authorization_mode="shared")
