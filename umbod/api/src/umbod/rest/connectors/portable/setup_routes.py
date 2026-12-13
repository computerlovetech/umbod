from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from starlette.requests import ClientDisconnect
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.managed.administration import PortableRuntimeConflict, PortableRuntimeUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.configuration_schema import MAX_CONFIGURATION_FIELDS, MAX_CONFIGURATION_VALUE_LENGTH, MAX_HTTP_TARGETS
from umbod.core.connectors.portable.managed.http_authentication import MAX_PORTABLE_BEARER_TOKEN_LENGTH
from umbod.core.connectors.portable.setup import NeedsAttention, Ready, SetupFailure, WaitingForUser

from .dependencies import PortableAdministrationAccess
from .request_body import json_object
from .setup_dependencies import HttpSetupAccess, parse_setup_id, require_empty_body, require_http_setup_access
from .setup_errors import invalid_setup_request, setup_not_found, setup_unavailable, setup_write_unconfirmed
from .setup_models import SetupApproval, SetupResponse, approval_error_details, setup_response


HTTP_SETUP_PREFIX = "/connectors/portable/http-setup"
router = APIRouter(
    prefix=HTTP_SETUP_PREFIX,
    tags=["portable connector setup"],
    dependencies=[Depends(require_http_setup_access)],
    responses={
        404: {"description": "Setup request not available"},
        422: {"description": "Invalid setup request"},
        503: {"description": "Setup state or write outcome unknown"},
    },
)

_APPROVAL_REQUEST = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": SetupApproval.model_json_schema()}},
    },
}


_APPROVAL_LIMIT = (
    MAX_HTTP_TARGETS * (6 * MAX_PORTABLE_BEARER_TOKEN_LENGTH + 4096)
    + MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 512)
)


async def _approval_input(request: Request, setup: HttpSetupAccess, identifier: UUID) -> SetupApproval:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        body = await json_object(request, _APPROVAL_LIMIT, too_large_code="invalid_http_setup_request")
        return SetupApproval.model_validate(body)
    except ValidationError as error:
        known_targets: set[str] = set()
        issues = error.errors(include_input=False, include_context=False, include_url=False)
        if any(len(issue["loc"]) > 1 and issue["loc"][0] == "http_targets" for issue in issues):
            review = await setup.status_by_id(identifier)
            if isinstance(review, WaitingForUser):
                known_targets = {target.target_id for target in review.http_targets}
        raise HTTPException(422, detail=approval_error_details(issues, known_targets)) from None
    except (ValueError, RecursionError, ClientDisconnect):
        raise invalid_setup_request() from None


def _result(result: WaitingForUser | Ready | NeedsAttention | SetupFailure) -> SetupResponse:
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


@router.get("/{setup_id}")
async def get_http_setup(setup_id: str, setup: HttpSetupAccess) -> SetupResponse:
    return _result(await setup.status_by_id(parse_setup_id(setup_id)))


@router.post("/{setup_id}/approve", openapi_extra=_APPROVAL_REQUEST)
async def approve_http_setup(
    setup_id: str, request: Request, setup: HttpSetupAccess, administration: PortableAdministrationAccess,
) -> SetupResponse:
    async def check_runtime(connector_id: UUID, configuration: dict[str, str]) -> bool:
        try:
            checked = await administration.check_configuration(connector_id, configuration)
        except (ManagedCatalogUnavailable, ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable):
            return False
        return isinstance(checked, ConnectorConfigurationCheckResult) and checked.valid

    identifier = parse_setup_id(setup_id)
    approval = await _approval_input(request, setup, identifier)
    return _result(await setup.approve(identifier, approval.http_targets, approval.configuration, check_runtime))


@router.post("/{setup_id}/cancel")
async def cancel_http_setup(setup_id: str, request: Request, setup: HttpSetupAccess) -> SetupResponse:
    identifier = parse_setup_id(setup_id)
    await require_empty_body(request)
    return _result(await setup.cancel(identifier))
