from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from messaging.ports import EventStream
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.managed.administration import (
    PortableConnectorRuntimeState,
    PortableRuntimeConflict,
    PortableRuntimeUnavailable,
    PortableToolsNotFound,
)
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection,
    ConfigurationRejection,
    ManagedConnectorConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import (
    MAX_CONFIGURATION_FIELDS,
    MAX_CONFIGURATION_VALUE_LENGTH,
    MAX_HTTP_TARGETS,
)
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationError,
    PortableHttpAuthenticationErrorCode, PortableHttpAuthenticationKey,
)
from umbod.core.connectors.portable.managed.pinned_source import PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConfigurationWriteUnconfirmed,
    ManagedConnectorDeletionResult,
    ManagedConnectorDeletionUnconfirmed,
    ManagedConnectorNotFound,
)

from umbod.core.connectors.portable.managed.revision_application import (
    AppliedPortableRevision, ApplyPortableRevision, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation.tools.configuration import AlwaysPublishActivationEvents
from umbod.core.invocation.tools.configuration_mutation import ConnectorToolConfigurationMutationPort
from umbod.rest.connectors.dependencies import get_connector_event_stream, get_connector_tool_configuration_mutation_port
from umbod.rest.connectors.schemas import (
    ConnectorPublicationResponse,
    ConnectorToolInvocationPolicyConflictResponse,
    ToolActivationBatchRequest,
    ToolActivationBatchResponse,
    ToolActivationBatchResponseItem,
)
from umbod.rest.connectors.tool_activation import default_unknown_tool_error, put_tool_activations

from .dependencies import (
    PortableAdministrationAccess, PortableApplyAuthor, PortableCatalogAccess, PortableDeletionAccess, PortableRevisionApplicationAccess,
    PortableHttpAuthenticationAccess,
    PortableRevisionAuthoringAccess, PortableRevisionReviewAccess, PortableRevisionStatusAccess,
)
from .diagnostics import PortableRecheckDiagnostics
from .models import (
    ActiveRevisionResponse,
    ApplyRevisionInput,
    ConfigurationInput,
    ConnectorConfigurationResponse,
    ConnectorList,
    ConnectorToolsResponse,
    InspectRevisionInput,
    PORTABLE_HTTP_AUTHENTICATION_INPUT,
    PortableHttpAuthenticationResponse,
    PutBearerPortableHttpInput,
    PutHeaderTokenPortableHttpInput,
    PutOAuth2PortableHttpInput,
    PutUnauthenticatedPortableHttpInput,
    RevisionReviewResponse,
    RevisionStatusResponse,
    configuration_response,
    http_authentication_response,
    revision_review_response,
    revision_status_response,
    tool_inventory_response,
)
from .request_body import MAX_AUTHENTICATION_BYTES, RequestTooLarge, decode_json_object, json_object, read_bounded_body

_MAX_REQUEST_BYTES = (
    MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024
)
_CONFIGURATION_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": ConfigurationInput.model_json_schema()}},
    },
}


_REVISION_PAIR_BYTES = 1024
_REVISION_APPLY_BYTES = _REVISION_PAIR_BYTES + MAX_HTTP_TARGETS * MAX_AUTHENTICATION_BYTES
_REVISION_INSPECT_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": InspectRevisionInput.model_json_schema()}},
    },
}
_REVISION_APPLY_BODY = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": ApplyRevisionInput.model_json_schema()}},
    },
}
_APPLY_ERROR_STATUS = {
    RevisionApplyErrorCode.CONNECTOR_NOT_FOUND: 404,
    RevisionApplyErrorCode.CANDIDATE_NOT_FOUND: 404,
    RevisionApplyErrorCode.STALE: 409,
    RevisionApplyErrorCode.ALREADY_ACTIVE: 409,
    RevisionApplyErrorCode.NOT_ELIGIBLE: 409,
    RevisionApplyErrorCode.STATE_CHANGED: 409,
    RevisionApplyErrorCode.DRAFTS_DISABLED: 409,
    RevisionApplyErrorCode.ASK_POLICY: 409,
    RevisionApplyErrorCode.INCOMPATIBLE: 422,
    RevisionApplyErrorCode.INVALID: 422,
    RevisionApplyErrorCode.CONFIGURATION_REJECTED: 422,
    RevisionApplyErrorCode.UNAVAILABLE: 503,
    RevisionApplyErrorCode.WRITE_UNCONFIRMED: 503,
}


_HTTP_AUTHENTICATION_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"oneOf": [
                    PutUnauthenticatedPortableHttpInput.model_json_schema(),
                    PutBearerPortableHttpInput.model_json_schema(),
                    PutHeaderTokenPortableHttpInput.model_json_schema(),
                    PutOAuth2PortableHttpInput.model_json_schema(),
                ]},
            },
        },
    },
}
_HTTP_AUTHENTICATION_ERROR_STATUS = {
    PortableHttpAuthenticationErrorCode.STALE: 409,
    PortableHttpAuthenticationErrorCode.TYPE_MISMATCH: 422,
    PortableHttpAuthenticationErrorCode.TARGET_UNDECLARED: 404,
    PortableHttpAuthenticationErrorCode.SECRET_UNAVAILABLE: 503,
    PortableHttpAuthenticationErrorCode.WRITE_UNCONFIRMED: 503,
}


class PortableCatalogRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
            except RevisionApplyError as error:
                detail = {"code": error.code.value}
                if error.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED:
                    detail["message"] = "The switch may have committed. Read the connector's revision endpoint before retrying."
                raise HTTPException(_APPLY_ERROR_STATUS[error.code], detail=detail) from None
            except PortableHttpAuthenticationError as error:
                raise HTTPException(_HTTP_AUTHENTICATION_ERROR_STATUS[error.code], detail={"code": error.code.value}) from None
            except ManagedConnectorNotFound:
                raise HTTPException(
                    404, detail={"code": "portable_connector_not_found"}
                ) from None
            except PortableRuntimeConflict as error:
                raise HTTPException(409, detail={"code": "portable_runtime_not_eligible", "reason": error.reason}) from None
            except PortableRuntimeUnavailable:
                raise HTTPException(503, detail={"code": "portable_runtime_unavailable"}) from None
            except ManagedCatalogUnavailable:
                raise HTTPException(
                    503, detail={"code": "portable_connector_catalog_unavailable"}
                ) from None
            except ManagedConfigurationWriteUnconfirmed:
                raise HTTPException(
                    503,
                    detail={
                        "code": "configuration_write_unconfirmed",
                        "message": "Reload the configuration before retrying.",
                    },
                ) from None

        return handle


PORTABLE_CONNECTORS_PREFIX = "/connectors/portable"

router = APIRouter(
    prefix=PORTABLE_CONNECTORS_PREFIX,
    tags=["portable connectors"],
    route_class=PortableCatalogRoute,
)


@router.get("")
async def list_portable_connectors(catalog: PortableCatalogAccess) -> ConnectorList:
    return ConnectorList(connectors=await catalog.list_connectors())


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_portable_connector(connector_id: str, deletion: PortableDeletionAccess) -> Response:
    try:
        result = await deletion.delete(_managed_id(connector_id))
    except ManagedConnectorDeletionUnconfirmed:
        raise HTTPException(503, detail={"code": "portable_connector_deletion_unconfirmed"}) from None
    if result is ManagedConnectorDeletionResult.DELETED:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    if result is ManagedConnectorDeletionResult.HAS_GRANTS:
        raise HTTPException(409, detail={"code": "portable_connector_has_grants"})
    raise RuntimeError("Portable connector deletion returned an invalid result")


@router.get("/{connector_id}/tools")
async def list_portable_tools(
    connector_id: str, catalog: PortableCatalogAccess,
) -> ConnectorToolsResponse:
    inventory = await catalog.read_tool_inventory(_managed_id(connector_id))
    return tool_inventory_response(inventory)


@router.get("/{connector_id}/revision")
async def read_active_portable_revision(
    connector_id: str, _author: PortableApplyAuthor, catalog: PortableCatalogAccess,
) -> ActiveRevisionResponse:
    return ActiveRevisionResponse(active_revision_id=await catalog.read_active_revision_id(_managed_id(connector_id)))


@router.get("/{connector_id}/revision/status")
async def read_portable_revision_status(
    connector_id: str, _author: PortableApplyAuthor, authoring: PortableRevisionAuthoringAccess, status: PortableRevisionStatusAccess,
) -> RevisionStatusResponse:
    managed_id = _managed_id(connector_id)
    return revision_status_response(await status.read_status(managed_id, authoring_enabled=await authoring.enabled()))


@router.post("/{connector_id}/revision/inspect", openapi_extra=_REVISION_INSPECT_BODY)
async def inspect_portable_revision(
    connector_id: str, request: Request, author: PortableApplyAuthor, review: PortableRevisionReviewAccess,
) -> RevisionReviewResponse:
    report = await review.inspect(author, await _revision_command(connector_id, request, InspectRevisionInput))
    return revision_review_response(report)


@router.post("/{connector_id}/revision/apply", openapi_extra=_REVISION_APPLY_BODY)
async def apply_portable_revision(
    connector_id: str,
    request: Request,
    author: PortableApplyAuthor,
    application: PortableRevisionApplicationAccess,
) -> AppliedPortableRevision:
    return await application.apply(author, await _revision_command(connector_id, request, ApplyRevisionInput))


async def _revision_command(
    connector_id: str, request: Request, model: type[InspectRevisionInput],
) -> ApplyPortableRevision:
    managed_id = _managed_id(connector_id)
    maximum = _REVISION_APPLY_BYTES if model is ApplyRevisionInput else _REVISION_PAIR_BYTES
    raw = await read_bounded_body(request, maximum)
    if isinstance(raw, RequestTooLarge):
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    try:
        body = model.model_validate(decode_json_object(raw))
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
    if not isinstance(body, ApplyRevisionInput):
        return ApplyPortableRevision(managed_id, body.candidate_revision_id, body.expected_active_revision_id)
    if len(raw) > _REVISION_PAIR_BYTES + len(body.http_authentication) * MAX_AUTHENTICATION_BYTES:
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    return ApplyPortableRevision(
        managed_id, body.candidate_revision_id, body.expected_active_revision_id,
        review_id=body.review_id, http_authentication=body.http_authentication,
    )


@router.get("/{connector_id}/http-authentication")
async def read_portable_http_authentication(
    connector_id: str, authentication: PortableHttpAuthenticationAccess,
) -> PortableHttpAuthenticationResponse:
    try:
        snapshot = await authentication.read(_managed_id(connector_id))
    except PinnedPortableSourceUnavailable:
        raise ManagedCatalogUnavailable() from None
    return http_authentication_response(snapshot)


@router.put(
    "/{connector_id}/http-authentication/{target_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    openapi_extra=_HTTP_AUTHENTICATION_BODY,
)
async def put_portable_http_authentication(
    connector_id: str, target_id: str, request: Request,
    authentication: PortableHttpAuthenticationAccess,
) -> Response:
    managed_id = _managed_id(connector_id)
    try:
        body = PORTABLE_HTTP_AUTHENTICATION_INPUT.validate_python(
            await json_object(
                request, MAX_AUTHENTICATION_BYTES,
                too_large_code="invalid_portable_request",
            ),
        )
    except (ValueError, RecursionError):
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
    await authentication.put(
        PortableHttpAuthenticationKey(managed_id, body.expected_active_revision_id, target_id), body,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{connector_id}/http-authentication/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_portable_http_authentication(
    connector_id: str, target_id: str, expected_active_revision_id: UUID,
    authentication: PortableHttpAuthenticationAccess,
) -> Response:
    await authentication.delete(
        PortableHttpAuthenticationKey(_managed_id(connector_id), expected_active_revision_id, target_id),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{connector_id}/runtime")
async def read_portable_runtime(
    connector_id: str, administration: PortableAdministrationAccess,
) -> PortableConnectorRuntimeState:
    return await administration.runtime_state(_managed_id(connector_id))


@router.put("/{connector_id}/publication")
async def publish_portable_connector(
    connector_id: str, request: Request, administration: PortableAdministrationAccess,
) -> ConnectorPublicationResponse:
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, detail={"code": "publication_body_not_allowed"})
    await administration.publish(_managed_id(connector_id))
    return ConnectorPublicationResponse(connector_id=connector_id, publication_status="published")


@router.delete("/{connector_id}/publication")
async def unpublish_portable_connector(
    connector_id: str, administration: PortableAdministrationAccess,
) -> ConnectorPublicationResponse:
    await administration.unpublish(_managed_id(connector_id))
    return ConnectorPublicationResponse(connector_id=connector_id, publication_status="unpublished")


@router.get("/{connector_id}/tools/activation")
async def list_portable_tool_activations(
    connector_id: str, administration: PortableAdministrationAccess,
) -> ToolActivationBatchResponse:
    managed_id = _managed_id(connector_id)
    configuration = await administration.list_tool_configuration(managed_id)
    return ToolActivationBatchResponse(
        connector_id=str(managed_id),
        tools=[ToolActivationBatchResponseItem(
            tool_id=tool.operation_name, activation_status=tool.activation_status.value,
            invocation_mode=tool.invocation_mode, policy_revision=tool.policy_revision,
        ) for tool in configuration],
    )


@router.put(
    "/{connector_id}/tools/activation", response_model=ToolActivationBatchResponse,
    responses={409: {"model": ConnectorToolInvocationPolicyConflictResponse}},
)
async def replace_portable_tool_activations(
    connector_id: str,
    body: ToolActivationBatchRequest,
    administration: PortableAdministrationAccess,
    mutation: Annotated[ConnectorToolConfigurationMutationPort, Depends(get_connector_tool_configuration_mutation_port)],
    events: Annotated[EventStream, Depends(get_connector_event_stream)],
) -> ToolActivationBatchResponse | JSONResponse:
    managed_id = _managed_id(connector_id)
    known_names = await administration.validate_tool_configuration_changes(
        managed_id, frozenset(item.tool_id for item in body.tools),
        enables_tools=any(item.activation_status == "enabled" for item in body.tools),
        changes_policy=any(item.invocation_mode is not None for item in body.tools),
    )
    if isinstance(known_names, PortableToolsNotFound):
        raise HTTPException(404, detail={"code": "portable_tool_not_found"})
    try:
        result = await put_tool_activations(
            connector_kind="portable", connector_id=portable_permission_id(managed_id), items=body.tools,
            known_operation_names=known_names, mutation_port=mutation, event_stream=events,
            activation_event_policy=AlwaysPublishActivationEvents(), unknown_tool_error=default_unknown_tool_error,
        )
    except HTTPException:
        raise
    except Exception:
        raise PortableRuntimeUnavailable() from None
    return result.model_copy(update={"connector_id": str(managed_id)}) if isinstance(result, ToolActivationBatchResponse) else result


@router.get("/{connector_id}/configuration")
async def read_portable_configuration(
    connector_id: str, catalog: PortableCatalogAccess
) -> ConnectorConfigurationResponse:
    managed = await catalog.read_configuration(_managed_id(connector_id))
    return configuration_response(managed)


@router.post("/{connector_id}/configuration/validations", openapi_extra=_CONFIGURATION_BODY)
async def check_portable_configuration(
    connector_id: str,
    request: Request,
    administration: PortableAdministrationAccess,
) -> ConnectorConfigurationCheckResult:
    managed_id = _managed_id(connector_id)
    body = await _configuration_input(request)
    checked = await administration.check_configuration(managed_id, body.configuration)
    if not isinstance(checked, ConnectorConfigurationCheckResult):
        raise _configuration_rejection(checked)
    return checked


@router.put("/{connector_id}/configuration", openapi_extra=_CONFIGURATION_BODY)
async def replace_portable_configuration(
    connector_id: str,
    catalog: PortableCatalogAccess,
    request: Request,
    administration: PortableAdministrationAccess,
    diagnostics: PortableRecheckDiagnostics,
) -> ConnectorConfigurationResponse:
    managed_id = _managed_id(connector_id)
    body = await _configuration_input(request)
    updated = await catalog.replace_configuration(managed_id, body.configuration)
    if not isinstance(updated, ManagedConnectorConfiguration):
        raise _configuration_rejection(updated)
    if await administration.recheck_published_configuration(managed_id) == "unavailable":
        diagnostics.report_unavailable()
    return configuration_response(updated)


def _configuration_rejection(rejection: ConfigurationRejection) -> HTTPException:
    if isinstance(rejection, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": rejection.code, "field": rejection.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})


def _managed_id(connector_id: str) -> UUID:
    try:
        return UUID(connector_id)
    except ValueError:
        raise ManagedConnectorNotFound() from None


async def _configuration_input(request: Request) -> ConfigurationInput:
    try:
        return ConfigurationInput.model_validate(await json_object(
            request, _MAX_REQUEST_BYTES, too_large_code="configuration_too_large",
        ))
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_configuration"}) from None
