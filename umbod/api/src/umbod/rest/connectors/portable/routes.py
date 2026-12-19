from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from umbod.core.connectors.portable.managed.http_revision import ApplyPortableRevision
from umbod.core.connectors.portable.managed.administration import (
    PortableConnectorRuntimeState,
    PortableRuntimeConflict,
    PortableRuntimeUnavailable,
)
from umbod.core.connectors.portable.managed.ports import (
    ManagedCatalogUnavailable,
    ManagedConfigurationWriteUnconfirmed,
    ManagedConnectorDeletionResult,
    ManagedConnectorDeletionUnconfirmed,
    ManagedConnectorNotFound,
)

from umbod.core.connectors.portable.managed.revision_application import (
    AppliedPortableRevision, RevisionApplyError, RevisionApplyErrorCode,
)

from umbod.core.connectors.portable.setup.interfaces import TargetInterfaces

from .dependencies import (
    PortableAdministrationAccess, PortableApplyAuthor, PortableCatalogAccess, PortableDeletionAccess, PortableRevisionApplicationAccess,
    managed_id_from_path,
    PortableRevisionAuthoringAccess, PortableRevisionReviewAccess, PortableRevisionStatusAccess,
)
from .models import (
    ActiveRevisionResponse,
    ApplyRevisionInput,
    InspectRevisionInput,
    RevisionReviewResponse,
    RevisionStatusResponse,
    revision_review_response,
    revision_status_response,
)
from .request_body import RequestTooLarge, decode_json_object, read_bounded_body
from .target_interfaces import MAX_TARGET_BYTES, TARGETS, RestTarget, target_error

_REVISION_PAIR_BYTES = 1024
_REVISION_APPLY_BYTES = _REVISION_PAIR_BYTES + MAX_TARGET_BYTES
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


class PortableCatalogRoute(APIRoute):
    interfaces = TARGETS
    validation_error_code = "invalid_portable_request"

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        targets = self.interfaces
        errors = tuple(entry.error.exception for entry in targets.entries)

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(422, detail={"code": self.validation_error_code}) from None
            except RevisionApplyError as error:
                detail = {"code": error.code.value}
                if error.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED:
                    detail["message"] = "The switch may have committed. Read the connector's revision endpoint before retrying."
                raise HTTPException(_APPLY_ERROR_STATUS[error.code], detail=detail) from None
            except errors as error:
                status_code, code = target_error(targets, error)
                raise HTTPException(status_code, detail={"code": code}) from None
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


@router.delete("/{connector_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_portable_connector(connector_id: str, deletion: PortableDeletionAccess) -> Response:
    try:
        result = await deletion.delete(managed_id_from_path(connector_id))
    except ManagedConnectorDeletionUnconfirmed:
        raise HTTPException(503, detail={"code": "portable_connector_deletion_unconfirmed"}) from None
    if result is ManagedConnectorDeletionResult.DELETED:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    if result is ManagedConnectorDeletionResult.HAS_GRANTS:
        raise HTTPException(409, detail={"code": "portable_connector_has_grants"})
    raise RuntimeError("Portable connector deletion returned an invalid result")


@router.get("/{connector_id}/revision")
async def read_active_portable_revision(
    connector_id: str, _author: PortableApplyAuthor, catalog: PortableCatalogAccess,
) -> ActiveRevisionResponse:
    return ActiveRevisionResponse(active_revision_id=await catalog.read_active_revision_id(managed_id_from_path(connector_id)))


@router.get("/{connector_id}/revision/status")
async def read_portable_revision_status(
    connector_id: str, _author: PortableApplyAuthor, authoring: PortableRevisionAuthoringAccess, status: PortableRevisionStatusAccess,
) -> RevisionStatusResponse:
    managed_id = managed_id_from_path(connector_id)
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
    managed_id = managed_id_from_path(connector_id)
    maximum = _REVISION_APPLY_BYTES if model is ApplyRevisionInput else _REVISION_PAIR_BYTES
    raw = await read_bounded_body(request, maximum)
    if isinstance(raw, RequestTooLarge):
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    try:
        body = model.model_validate(decode_json_object(raw))
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_portable_request"}) from None
    if isinstance(body, ApplyRevisionInput) and len(raw) > _REVISION_PAIR_BYTES + body.replacement_bytes():
        raise HTTPException(422, detail={"code": "invalid_portable_request"})
    return body.command(managed_id)


def target_router(targets: TargetInterfaces[RestTarget]) -> APIRouter:
    class RegisteredTargetRoute(PortableCatalogRoute):
        interfaces = targets

    registered = APIRouter(route_class=RegisteredTargetRoute)
    for entry in targets.entries:
        entry.register(registered)
    return registered


router.include_router(target_router(TARGETS))


@router.get("/{connector_id}/runtime")
async def read_portable_runtime(
    connector_id: str, administration: PortableAdministrationAccess,
) -> PortableConnectorRuntimeState:
    return await administration.runtime_state(managed_id_from_path(connector_id))
