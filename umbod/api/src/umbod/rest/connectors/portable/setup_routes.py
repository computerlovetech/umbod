from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from starlette.requests import ClientDisconnect
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.managed.administration import PortableRuntimeConflict, PortableRuntimeUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.configuration_schema import MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH
from umbod.core.connectors.portable.setup import NeedsAttention, Ready, SetupFailure, WaitingForUser

from umbod.core.connectors.portable.setup.models import TargetReview

from .dependencies import PortableAdministrationAccess
from .request_body import json_object
from .target_interfaces import MAX_TARGET_BYTES, TARGETS
from .routes import PortableCatalogRoute
from .setup_dependencies import PortableSetupAccess, parse_setup_id, require_portable_setup_access, require_setup_access
from .setup_errors import invalid_setup_request, setup_not_found, setup_unavailable, setup_write_unconfirmed
from .setup_models import SetupApproval, SetupPublication, SetupResponse, approval_error_details, setup_response


PORTABLE_SETUP_PREFIX = "/connectors/portable/setup"
router = APIRouter(
    prefix=PORTABLE_SETUP_PREFIX,
    route_class=PortableCatalogRoute,
    tags=["portable connector setup"],
    dependencies=[Depends(require_setup_access), Depends(require_portable_setup_access)],
    responses={
        404: {"description": "Setup request not available"},
        422: {"description": "Invalid setup request"},
        503: {"description": "Setup state or write outcome unknown"},
    },
)


def _json_request(model: type[SetupPublication]) -> dict[str, object]:
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        },
    }


_APPROVAL_LIMIT = (
    MAX_TARGET_BYTES
    + MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 512)
)


async def _setup_body(request: Request, limit: int) -> object:
    content_types = request.headers.getlist("content-type")
    if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        return await json_object(request, limit, too_large_code="invalid_connector_setup_request")
    except (ValueError, RecursionError, ClientDisconnect):
        raise invalid_setup_request() from None


async def _approval_input(request: Request, setup: PortableSetupAccess, identifier: UUID) -> SetupApproval:
    try:
        return SetupApproval.model_validate(await _setup_body(request, _APPROVAL_LIMIT))
    except ValidationError as error:
        targets: tuple[TargetReview, ...] = ()
        names = {entry.field for entry in TARGETS.entries}
        issues = error.errors(include_input=False, include_context=False, include_url=False)
        if any(len(issue["loc"]) > 1 and issue["loc"][0] in names for issue in issues):
            review = await setup.status_by_id(identifier)
            if isinstance(review, WaitingForUser):
                targets = review.targets
        raise HTTPException(422, detail=approval_error_details(issues, targets)) from None


def review(result: WaitingForUser | Ready | NeedsAttention | SetupFailure) -> SetupResponse:
    if not isinstance(result, SetupFailure):
        return setup_response(result)
    match result.code:
        case "not_found" | "ineligible":
            raise setup_not_found()
        case "idempotency_conflict":
            raise invalid_setup_request()
        case "configuration_failed":
            raise HTTPException(422, detail=[{"loc": ["body", "configuration"]}])
        case "write_unconfirmed":
            raise setup_write_unconfirmed()
        case _:
            raise setup_unavailable()


async def approve_portable_setup(
    identifier: UUID, request: Request, setup: PortableSetupAccess, administration: PortableAdministrationAccess,
) -> SetupResponse:
    async def check_runtime(connector_id: UUID, configuration: dict[str, str]) -> bool:
        try:
            checked = await administration.check_configuration(connector_id, configuration)
        except (ManagedCatalogUnavailable, ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable):
            return False
        return isinstance(checked, ConnectorConfigurationCheckResult) and checked.valid

    approval = await _approval_input(request, setup, identifier)
    return review(await setup.approve(identifier, approval.bindings(), approval.configuration, check_runtime))


@router.post(
    "/{setup_id}/publish", status_code=204, openapi_extra=_json_request(SetupPublication),
    responses={409: {"description": "Connector not eligible for publication"}},
)
async def publish_portable_setup(
    setup_id: str, request: Request, administration: PortableAdministrationAccess,
) -> None:
    identifier = parse_setup_id(setup_id)
    try:
        publication = SetupPublication.model_validate(await _setup_body(request, 1024))
    except ValidationError:
        raise invalid_setup_request() from None
    await administration.publish_setup(publication.connector_id, identifier, publication.active_revision_id)
