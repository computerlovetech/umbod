from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from starlette.requests import ClientDisconnect
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.portable.managed.administration import PortableRuntimeConflict, PortableRuntimeUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.http_authentication import (
    BearerPortableHttp,
    MAX_PORTABLE_BEARER_TOKEN_LENGTH,
    PortableHttpAuthentication,
    UnauthenticatedPortableHttp,
)
from umbod.core.connectors.portable.setup import NeedsAttention, Ready, SetupFailure, WaitingForUser

from .dependencies import PortableAdministrationAccess
from .request_body import json_object, read_bounded_body
from .setup_dependencies import HttpSetupAccess, require_http_setup_access
from .setup_errors import invalid_setup_request, setup_not_found, setup_unavailable, setup_write_unconfirmed
from .setup_models import SETUP_APPROVAL_INPUT, SetupResponse, approval_error_details, setup_response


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
        "content": {
            "application/json": {
                "schema": {"oneOf": [
                    UnauthenticatedPortableHttp.model_json_schema(),
                    BearerPortableHttp.model_json_schema(),
                ]},
            },
        },
    },
}


def _setup_id(value: str) -> UUID:
    try:
        setup_id = UUID(value)
    except ValueError:
        raise setup_not_found() from None
    if str(setup_id) != value:
        raise setup_not_found()
    return setup_id


async def _approval_input(request: Request) -> PortableHttpAuthentication:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        body = await json_object(request, 6 * MAX_PORTABLE_BEARER_TOKEN_LENGTH + 4096,
                                 too_large_code="invalid_http_setup_request")
        return SETUP_APPROVAL_INPUT.validate_python(body)
    except ValidationError as error:
        raise HTTPException(422, detail=approval_error_details(error)) from None
    except (ValueError, RecursionError, ClientDisconnect):
        raise invalid_setup_request() from None


async def _require_empty_body(request: Request) -> None:
    try:
        body = await read_bounded_body(request, 0)
    except ClientDisconnect:
        raise invalid_setup_request() from None
    if body != b"":
        raise invalid_setup_request()


def _result(result: WaitingForUser | Ready | NeedsAttention | SetupFailure) -> SetupResponse:
    if not isinstance(result, SetupFailure):
        return setup_response(result)
    match result.code:
        case "not_found" | "ineligible":
            raise setup_not_found()
        case "idempotency_conflict":
            raise invalid_setup_request()
        case "configuration_failed":
            raise HTTPException(422, detail={"code": "configuration_check_failed"})
        case "write_unconfirmed":
            raise setup_write_unconfirmed()
        case _:
            raise setup_unavailable()


@router.get("/{setup_id}")
async def get_http_setup(setup_id: str, setup: HttpSetupAccess) -> SetupResponse:
    return _result(await setup.status_by_id(_setup_id(setup_id)))


@router.post("/{setup_id}/approve", openapi_extra=_APPROVAL_REQUEST)
async def approve_http_setup(
    setup_id: str, request: Request, setup: HttpSetupAccess, administration: PortableAdministrationAccess,
) -> SetupResponse:
    async def check_defaults(connector_id: UUID) -> bool:
        try:
            checked = await administration.check_configuration(connector_id, {})
        except (ManagedCatalogUnavailable, ManagedConnectorNotFound, PortableRuntimeConflict, PortableRuntimeUnavailable):
            return False
        return isinstance(checked, ConnectorConfigurationCheckResult) and checked.valid

    identifier = _setup_id(setup_id)
    return _result(await setup.approve(identifier, await _approval_input(request), check_defaults))


@router.post("/{setup_id}/cancel")
async def cancel_http_setup(setup_id: str, request: Request, setup: HttpSetupAccess) -> SetupResponse:
    identifier = _setup_id(setup_id)
    await _require_empty_body(request)
    return _result(await setup.cancel(identifier))
