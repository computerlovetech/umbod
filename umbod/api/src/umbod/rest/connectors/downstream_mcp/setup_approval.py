from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ConfigDict, Field, SecretStr, TypeAdapter
from starlette.requests import ClientDisconnect

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries, DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition, EndpointUrl, PublicPath
from umbod.core.connectors.downstream_mcp.setup import (
    DownstreamSetupConflict, DownstreamSetupEndpoint, DownstreamSetupName, PendingDownstreamSetup,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import (
    CredentialAction, SetupAuthentication, StaticAuthentication, authentication_for,
)
from umbod.core.connectors.setup import SetupFailure
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import json_object
from umbod.rest.connectors.portable.setup_dependencies import parse_setup_id, require_setup_access
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable

from .dependencies import get_downstream_connector_queries, get_downstream_connector_updater
from .errors import setup_conflict
from .setup_routes import Registered, SetupAccess

router = APIRouter(dependencies=[Depends(require_setup_access)])
_DEFINITION = TypeAdapter(ConnectorDefinition)
_ENDPOINT = TypeAdapter(DownstreamSetupEndpoint)


class UpdateApproval(Model):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)

    display_name: DownstreamSetupName
    endpoint_url: EndpointUrl
    capability_description: CapabilityDescription
    tool_name_prefix: ToolNamePrefix = Field(max_length=128)
    public_path: PublicPath
    authentication: SetupAuthentication
    credential_action: CredentialAction
    bearer_token: SecretStr = Field(repr=False)

    def reviewed_definition(self, pending: PendingDownstreamSetup, current: ConnectorDefinition) -> ConnectorDefinition:
        if self.authentication != pending.authentication or self.credential_action != pending.credential_action:
            raise DownstreamSetupConflict
        token = self.bearer_token.get_secret_value()
        if self.credential_action == "replace":
            if not token.strip() or not token.isprintable():
                raise ValueError("Invalid replacement")
        elif token:
            raise ValueError("Unexpected credential")
        if self.credential_action == "preserve":
            if self.authentication != authentication_for(current):
                raise DownstreamSetupConflict
            if current.auth_type != "none" and current.endpoint_url != self.endpoint_url:
                raise ValueError("Destination change requires new credentials")
        endpoint = self.endpoint_url if self.endpoint_url == current.endpoint_url else _ENDPOINT.validate_python(self.endpoint_url)
        fields = self.model_dump(exclude={"authentication", "credential_action", "bearer_token"})
        fields.update(connector_id=current.connector_id, auth_type=self.authentication.auth_type, endpoint_url=endpoint)
        if isinstance(self.authentication, StaticAuthentication):
            fields["header_type"] = self.authentication.header_type
            if self.authentication.custom_header_name:
                fields["custom_header_name"] = self.authentication.custom_header_name
        return _DEFINITION.validate_python(fields)


@router.post("/setup/{setup_id}/approve", openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": UpdateApproval.model_json_schema()}}},
})
async def approve_downstream_update(
    setup_id: str, request: Request, setup: SetupAccess,
    queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)],
    updater: Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)],
) -> Registered:
    identifier = parse_setup_id(setup_id)
    pending = await setup.browser_review(identifier)
    if isinstance(pending, SetupFailure):
        raise setup_not_found() if pending.code == "not_found" else setup_unavailable()
    if not isinstance(pending, PendingDownstreamSetup) or not pending.connector_id:
        raise setup_conflict()
    try:
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ValueError("Expected JSON")
        body = await json_object(request, 131072, too_large_code="invalid_downstream_setup")
        approval = UpdateApproval.model_validate(body)
        current = await queries.get(pending.connector_id)
        definition = approval.reviewed_definition(pending, current)
        await updater.update(current, definition, approval.bearer_token.get_secret_value(), setup_id=identifier)
    except (DownstreamSetupConflict, DownstreamConnectorNotFoundError):
        raise setup_conflict() from None
    except (ClientDisconnect, RecursionError, ValueError):
        raise HTTPException(422, detail={"code": "invalid_downstream_setup"}) from None
    return Registered(status="registered", connector_id=pending.connector_id, authorization_mode="shared")
