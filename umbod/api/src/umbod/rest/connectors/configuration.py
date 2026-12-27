from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import TypeAdapter
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult

from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.connectors.sdk.managed.catalog_models import (
    ManagedConnectorConfiguration,
    SavedConfiguration,
)

from .configuration_contract import (
    ConfigurationConflictResponse, ConfigurationInput, ConfigurationResponse, ConfigurationValidationResponse,
    DOWNSTREAM_INPUT, downstream_response, save_input_schema,
)
from .configuration_dependencies import Factories, get_configuration_form, get_configuration_writer
from .downstream_mcp.errors import present_downstream_mcp_error
from .downstream_mcp.schemas import BearerConfigurationRequest, ConnectorConfigurationRequest
from .sdk.configuration import MAX_SDK_BYTES, read_sdk_configuration, rejection
from .sdk.dependencies import SdkTarget, sdk_administration
from .sdk.request_body import decode_json_object, json_object
from .sdk.routes import SdkCatalogRoute


class SubmissionRoute(SdkCatalogRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except ConfigurationInvalid:
                raise HTTPException(422, detail={"code": "configuration_invalid"}) from None
            except ConfigurationUnavailable:
                raise HTTPException(503, detail={"code": "configuration_unavailable"}) from None

        return handle


class ConfigurationRoute(SubmissionRoute):
    validation_error_code = "invalid_configuration_request"


router = APIRouter(tags=["connector configuration"], route_class=SubmissionRoute)
_SDK = "/connectors/sdk/{connector_id}/configuration"
router.add_api_route(_SDK, read_sdk_configuration, methods=["GET"])

forms = APIRouter(
    prefix="/connectors/{connector_kind}/{connector_id}/configuration",
    tags=["connector configuration"], route_class=ConfigurationRoute,
    responses={
        409: {"model": ConfigurationConflictResponse, "description": "Configuration changed, unsupported or unavailable for this operation"},
        422: {"model": ConfigurationValidationResponse, "description": "Invalid request, field constraints or connection settings"},
        503: {"description": "Configuration check unavailable; retry later"},
    },
)
FormAccess = Annotated[SdkTarget, Depends(get_configuration_form)]
Writer = Annotated[DownstreamConnectorUpdater, Depends(get_configuration_writer)]
_DOWNSTREAM = TypeAdapter(ConnectorConfigurationRequest)
_BODY = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": ConfigurationInput.model_json_schema()},
}}}


_SAVE_BODY = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": save_input_schema()},
}}}


def _invalid() -> HTTPException:
    return HTTPException(422, detail={"code": "invalid_configuration_request"})


def _conflict() -> HTTPException:
    return HTTPException(409, detail={"code": "configuration_changed"})


@forms.post("/validations", openapi_extra=_BODY)
async def check_configuration(
    target: FormAccess, request: Request, factories: Factories,
) -> ConnectorConfigurationCheckResult:
    _require_json(request)
    try:
        payload = await json_object(request, MAX_SDK_BYTES, too_large_code="configuration_too_large")
        body = ConfigurationInput.model_validate(payload)
    except ValueError, RecursionError:
        raise _invalid() from None
    administration = await sdk_administration(target.catalog, factories, request)
    snapshot = await _sdk_snapshot(target, body)
    checked = await administration.check_configuration(snapshot, body.configuration)
    if not isinstance(checked, ConnectorConfigurationCheckResult):
        raise rejection(checked)
    return checked


@forms.put("", openapi_extra=_SAVE_BODY)
async def save_configuration(
    connector_id: str, target: Writer, request: Request,
) -> ConfigurationResponse:
    _require_json(request)
    try:
        candidate = DOWNSTREAM_INPUT.validate_python(decode_json_object(await request.body()))
        body = _DOWNSTREAM.validate_python(candidate["configuration"])
    except ValueError, RecursionError:
        raise _invalid() from None
    if body.bearer_token is not None:
        _require_replacement(body.bearer_token)
    try:
        updated = await target.configure(
            connector_id, body.endpoint_url,
            authentication=body if isinstance(body, BearerConfigurationRequest) else "none",
            replacement_token=body.bearer_token or "",
            changes=candidate["metadata"].model_dump(exclude_unset=True) if "metadata" in candidate else {},
        )
    except (DownstreamConnectorNotFoundError, DownstreamConnectorValidationError, ValueError) as error:
        raise present_downstream_mcp_error(error) from None
    return downstream_response(updated)


def _require_replacement(value: str) -> None:
    if not value.strip() or value.strip() == "**********":
        raise _invalid()


async def _sdk_snapshot(target: SdkTarget, body: ConfigurationInput) -> ManagedConnectorConfiguration:
    current = await target.catalog.read_configuration(target.identifier)
    if body.expected_revision and body.expected_revision != current.revision:
        raise _conflict()
    if not body.expected_revision and isinstance(current.configuration, SavedConfiguration):
        omitted = current.configuration.values.keys() - body.configuration.keys()
        if any(not field.required and field.name in omitted for field in current.fields):
            raise _conflict()
    return current


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if len(request.headers.getlist("content-type")) != 1 or media_type != "application/json":
        raise _invalid()


router.include_router(forms)
