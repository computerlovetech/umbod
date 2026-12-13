from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ConfigDict, Field
from starlette.requests import ClientDisconnect

from umbod.core.configuration.persistence import TextCipher
from umbod.core.connectors.native.setup import (
    NativeField, NativeFreshCredentialsRequired, NativeReady, NativeReview, NativeSetupService,
)
from umbod.core.connectors.setup import NeedsAttention, SetupFailure
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import json_object
from umbod.rest.connectors.portable.setup_dependencies import parse_setup_id, require_empty_body, require_setup_access
from umbod.rest.connectors.portable.setup_errors import invalid_setup_request, setup_not_found, setup_unavailable, setup_write_unconfirmed

from .dependencies import get_configuration_cipher, get_native_setup_service

NATIVE_SETUP_PREFIX = "/connectors/native/setup"
router = APIRouter(prefix=NATIVE_SETUP_PREFIX, tags=["native connector setup"], dependencies=[Depends(require_setup_access)])
SetupAccess = Annotated[NativeSetupService, Depends(get_native_setup_service)]
ConfigurationCipher = Annotated[TextCipher, Depends(get_configuration_cipher)]


_APPROVAL_LIMIT = 128 * 1024
_SettingText = Annotated[str, Field(max_length=_APPROVAL_LIMIT)]


class NativeApproval(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    settings: dict[_SettingText, _SettingText] = Field(repr=False)


class PendingReview(Model):
    status: Literal["waiting_for_user"]
    setup_id: UUID
    expires_at: datetime
    connector_id: str
    connector_name: str
    fields: tuple[NativeField, ...]
    settings: dict[str, str] = Field(repr=False)
    configuration_saved: bool


class Ready(Model):
    status: Literal["ready"]
    connector_id: str


class ClosedReview(Model):
    status: Literal["needs_attention"]
    reason: Literal["cancelled", "expired", "configuration_changed", "connector_unavailable"]


Review = Annotated[PendingReview | Ready | ClosedReview, Field(discriminator="status")]


def _review(result: NativeReview | NativeReady | NeedsAttention | SetupFailure) -> Review:
    if isinstance(result, NativeReview):
        public = {field.name for field in result.fields if not field.secret}
        return PendingReview(
            status="waiting_for_user", setup_id=result.setup_id, expires_at=result.expires_at,
            connector_id=result.connector_id, connector_name=result.connector_name, fields=result.fields,
            settings={name: value for name, value in result.settings.items() if name in public},
            configuration_saved=result.configuration_saved,
        )
    if isinstance(result, NativeReady):
        return Ready(status="ready", connector_id=result.connector_id)
    if isinstance(result, NeedsAttention):
        return ClosedReview(status="needs_attention", reason=result.reason)
    match result.code:
        case "not_found" | "ineligible":
            raise setup_not_found()
        case "configuration_failed" | "idempotency_conflict":
            raise invalid_setup_request()
        case "write_unconfirmed":
            raise setup_write_unconfirmed()
        case _:
            raise setup_unavailable()


async def _approval(request: Request) -> NativeApproval:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        body = await json_object(request, _APPROVAL_LIMIT, too_large_code="invalid_http_setup_request")
        return NativeApproval.model_validate(body)
    except (ValueError, RecursionError, ClientDisconnect):
        raise invalid_setup_request() from None


@router.get("/{setup_id}")
async def get_native_setup(setup_id: str, setup: SetupAccess, cipher: ConfigurationCipher) -> Review:
    return _review(await setup.browser_review(parse_setup_id(setup_id), cipher))


@router.post("/{setup_id}/approve", openapi_extra={
    "requestBody": {"required": True, "content": {"application/json": {"schema": NativeApproval.model_json_schema()}}},
})
async def approve_native_setup(setup_id: str, request: Request, setup: SetupAccess, cipher: ConfigurationCipher) -> Review:
    identifier = parse_setup_id(setup_id)
    approval = await _approval(request)
    result = await setup.approve(identifier, approval.settings, cipher)
    if isinstance(result, NativeFreshCredentialsRequired):
        raise HTTPException(422, detail="fresh_credentials_required")
    return _review(result)


@router.post("/{setup_id}/cancel")
async def cancel_native_setup(setup_id: str, request: Request, setup: SetupAccess) -> Review:
    identifier = parse_setup_id(setup_id)
    await require_empty_body(request)
    return _review(await setup.cancel(identifier))
