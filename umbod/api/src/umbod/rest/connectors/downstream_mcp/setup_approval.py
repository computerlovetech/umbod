from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import ConfigDict, Field, SecretStr, TypeAdapter, field_validator
from starlette.requests import ClientDisconnect

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.core.capabilities.tools.names import ToolNamePrefix
from umbod.core.connectors.downstream_mcp.errors import (
    DownstreamConnectorConflictError, DownstreamConnectorNotFoundError, DownstreamCredentialMissingError,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import (
    PersonalOAuthConfigurationConflict, PersonalOAuthConfigurationStore, PersonalOAuthConfigurationUnavailable,
    PersonalOAuthSettings, ReplacePersonalOAuthConfiguration,
)
from umbod.core.connectors.downstream_mcp.setup_identity import ReviewedReplacement, SetupActor
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorQueries, DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.models import ConnectorDefinition, EndpointUrl, PublicPath
from umbod.core.connectors.downstream_mcp.setup import (
    ClosedDownstreamSetup, DownstreamSetupConflict, DownstreamSetupEndpoint, DownstreamSetupName,
    PendingDownstreamUpdate, PendingPersonalCreation, PendingPersonalReplacement, RegisteredDownstreamSetup,
    ReprepareDownstreamSetup, ReviewVersion,
)
from umbod.core.connectors.downstream_mcp.setup.authentication import (
    ConcreteAuthentication, CredentialAction, StaticAuthentication, authentication_for,
)
from umbod.core.connectors.setup import SetupFailure
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import json_object
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed

from .dependencies import Factories, get_downstream_connector_queries, get_downstream_connector_updater, get_personal_oauth_configuration_store
from .personal_oauth_setup import Administration, SaveResult
from .personal_validation import require_confidential_encryption, require_personal_configuration_available
from .review_access import ReviewActor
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


class ReplacementApproval(Model):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, frozen=True)

    review_version: int = Field(strict=True, ge=0, le=0)
    expected_revision: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")
    expected_policy_revision: str = Field(strict=True, min_length=1, max_length=128)
    settings: PersonalOAuthSettings = Field(repr=False)
    confirm_replacement: Literal[True]

    @field_validator("confirm_replacement", mode="before")
    @classmethod
    def require_confirmation(cls, value: object) -> Literal[True]:
        if value is not True:
            raise ValueError("Replacement confirmation required")
        return True


async def _submission[Submission: Model](
    request: Request, model: type[Submission], error_code: str,
) -> Submission:
    try:
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ValueError("Expected JSON")
        body = await json_object(request, 131072, too_large_code=error_code)
        return model.model_validate(body)
    except (ClientDisconnect, RecursionError, ValueError):
        invalid = HTTPException(422, detail={"code": error_code})
    raise invalid


async def reprepare_downstream_update(identifier: UUID, request: Request, setup: SetupAccess) -> PendingUpdate:
    correction = await _submission(request, ReprepareDownstreamSetup, "invalid_downstream_setup")
    result = await setup.reprepare(identifier, correction)
    if isinstance(result, SetupFailure) and result.code == "configuration_failed":
        raise HTTPException(422, detail={"code": "invalid_downstream_setup"})
    if isinstance(result, SetupFailure) and result.code == "ineligible":
        raise setup_conflict()
    response = review(result)
    if not isinstance(response, PendingUpdate):
        raise setup_conflict()
    return response


def _replacement_conflict() -> HTTPException:
    return HTTPException(409, detail={"code": "personal_oauth_configuration_conflict"})


async def _replace(
    pending: PendingPersonalReplacement, request: Request, actor: SetupActor, factories: Factories,
    store: PersonalOAuthConfigurationStore, administration: Administration,
) -> SaveResult:
    require_personal_configuration_available(factories)
    body = await _submission(request, ReplacementApproval, "invalid_personal_oauth_configuration")
    if (
        body.review_version != pending.review_version or body.expected_revision != pending.expected_revision
        or body.expected_policy_revision != pending.expected_policy_revision
    ):
        raise _replacement_conflict()
    require_confidential_encryption(body.settings, factories)
    command = ReplacePersonalOAuthConfiguration(
        connector_id=pending.connector_id, expected_revision=body.expected_policy_revision, settings=body.settings,
        review=ReviewedReplacement(
            setup_id=pending.setup_id, actor=actor, expected_revision=body.expected_revision, review_version=body.review_version,
        ),
    )
    try:
        return await administration.replace(store, command)
    except (DownstreamSetupConflict, PersonalOAuthConfigurationConflict, PersonalOAuthConfigurationUnavailable):
        failure = _replacement_conflict()
    except Exception:
        failure = setup_write_unconfirmed()
    raise failure


DownstreamApproval = Callable[[UUID], Awaitable[Registered | SaveResult]]


def get_downstream_approval(
    request: Request, setup: SetupAccess, actor: ReviewActor, factories: Factories,
    store: Annotated[PersonalOAuthConfigurationStore, Depends(get_personal_oauth_configuration_store)],
    administration: Administration,
    queries: Annotated[DownstreamConnectorQueries, Depends(get_downstream_connector_queries)],
    updater: Annotated[DownstreamConnectorUpdater, Depends(get_downstream_connector_updater)],
) -> DownstreamApproval:
    async def approve(identifier: UUID) -> Registered | SaveResult:
        pending = await setup.browser_review(identifier, actor=actor)
        if isinstance(pending, PendingPersonalCreation):
            raise setup_not_found()
        if isinstance(pending, PendingPersonalReplacement):
            if actor is None:
                raise setup_not_found()
            return await _replace(pending, request, actor, factories, store, administration)
        if isinstance(pending, (ClosedDownstreamSetup, RegisteredDownstreamSetup)) and pending.mechanism:
            raise _replacement_conflict()
        if isinstance(pending, SetupFailure):
            raise setup_not_found() if pending.code == "not_found" else setup_unavailable()
        if isinstance(pending, RegisteredDownstreamSetup):
            return Registered(status="registered", connector_id=pending.connector_id, authorization_mode=pending.authorization_mode)
        if not isinstance(pending, PendingDownstreamUpdate):
            raise setup_conflict()
        return await _approve_shared(pending, request, queries, updater)

    return approve


async def _approve_shared(
    pending: PendingDownstreamUpdate, request: Request, queries: DownstreamConnectorQueries, updater: DownstreamConnectorUpdater,
) -> Registered:
    try:
        approval = await _submission(request, UpdateApproval, "invalid_downstream_setup")
        current = await queries.get(pending.connector_id)
        definition = approval.reviewed_definition(pending, current)
        await updater.update(
            current, definition, approval.bearer_token.get_secret_value(), setup_id=pending.setup_id,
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
