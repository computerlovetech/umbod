from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import TypeAdapter, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult as PortableCheck

from umbod.core.administrator.connectors.native_configuration import ConfigurationConflict, NativeConfiguration
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.native.validation import FreshCredentialsRequired
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedConnectorConfiguration,
    SavedConfiguration,
)

from .configuration_contract import (
    ConfigurationConflictResponse, ConfigurationInput, ConfigurationResponse, ConfigurationValidationResponse,
    DOWNSTREAM_INPUT, downstream_response, native_response, native_schema, save_input_schema,
)
from .configuration_dependencies import Factories, Form, get_configuration_form, get_configuration_writer, get_native_form
from .downstream_mcp.errors import present_downstream_mcp_error
from .downstream_mcp.schemas import BearerConfigurationRequest, ConnectorConfigurationRequest
from .portable.configuration import CHANGES_BODY, MAX_PORTABLE_BYTES, read_portable_configuration, rejection, save_portable_changes
from .portable.dependencies import PortableTarget, portable_administration
from .portable.request_body import decode_json_object, json_object
from .portable.routes import PortableCatalogRoute


class SubmissionRoute(PortableCatalogRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except FreshCredentialsRequired:
                raise HTTPException(422, detail={"code": "fresh_credentials_required"}) from None
            except ConfigurationInvalid:
                raise HTTPException(422, detail={"code": "configuration_invalid"}) from None
            except ConfigurationUnavailable:
                raise HTTPException(503, detail={"code": "configuration_unavailable"}) from None

        return handle


class ConfigurationRoute(SubmissionRoute):
    validation_error_code = "invalid_configuration_request"


router = APIRouter(tags=["connector configuration"], route_class=SubmissionRoute)
_PORTABLE = "/connectors/portable/{connector_id}/configuration"
router.add_api_route(_PORTABLE, read_portable_configuration, methods=["GET"])
router.add_api_route(_PORTABLE, save_portable_changes, methods=["PUT"], openapi_extra=CHANGES_BODY)

forms = APIRouter(
    prefix="/connectors/{connector_kind}/{connector_id}/configuration",
    tags=["connector configuration"], route_class=ConfigurationRoute,
    responses={
        409: {"model": ConfigurationConflictResponse, "description": "Configuration changed, unsupported or unavailable for this operation"},
        422: {"model": ConfigurationValidationResponse, "description": "Invalid request, field constraints or connection settings"},
        503: {"description": "Configuration check unavailable; retry later"},
    },
)
FormAccess = Annotated[Form, Depends(get_configuration_form)]
Writer = Annotated[NativeConfiguration | DownstreamConnectorUpdater, Depends(get_configuration_writer)]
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


@forms.get("")
async def read_configuration(target: Annotated[NativeConfiguration, Depends(get_native_form)]) -> ConfigurationResponse:
    try:
        return native_response(target, native_schema(target.definition.configuration_schema), await target.read())
    except ConfigurationConflict:
        raise _conflict() from None


@forms.post("/validations", openapi_extra=_BODY)
async def check_configuration(
    target: FormAccess, request: Request, factories: Factories,
) -> ConnectorConfigurationCheckResult:
    body = await _input(request, target)
    if isinstance(target, NativeConfiguration):
        _validate_native(target, body)
        try:
            return await target.check(body.configuration, body.expected_revision)
        except ConfigurationConflict:
            raise _conflict() from None
        except ValidationError as error:
            raise _field_errors(target, error) from None
    administration = await portable_administration(target.catalog, factories, request)
    snapshot = await _portable_snapshot(target, body)
    checked = await administration.check_configuration(snapshot, body.configuration)
    if not isinstance(checked, PortableCheck):
        raise rejection(checked)
    return ConnectorConfigurationCheckResult.model_validate(checked.model_dump())


@forms.put("", openapi_extra=_SAVE_BODY)
async def save_configuration(
    connector_id: str, target: Writer, request: Request,
) -> ConfigurationResponse:
    if isinstance(target, DownstreamConnectorUpdater):
        return await _save_downstream(target, connector_id, await _payload(request, target))
    body = await _input(request, target)
    _validate_native(target, body)
    try:
        saved = await target.save(body.configuration, body.expected_revision)
    except ConfigurationConflict:
        raise _conflict() from None
    except ValidationError as error:
        raise _field_errors(target, error) from None
    return native_response(target, native_schema(target.definition.configuration_schema), saved)


async def _save_downstream(
    target: DownstreamConnectorUpdater, connector_id: str, payload: object,
) -> ConfigurationResponse:
    try:
        candidate = DOWNSTREAM_INPUT.validate_python(payload)
        body = _DOWNSTREAM.validate_python(candidate["configuration"])
    except ValidationError:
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


def _validate_native(target: NativeConfiguration, body: ConfigurationInput) -> None:
    schema = native_schema(target.definition.configuration_schema)
    for name, value in body.configuration.items():
        if name not in schema.properties:
            raise _invalid()
        field = schema.properties[name]
        if field["type"] == "string" and not isinstance(value, str):
            raise _invalid()
        if field["writeOnly"]:
            _require_replacement(value)


async def _portable_snapshot(target: PortableTarget, body: ConfigurationInput) -> ManagedConnectorConfiguration:
    current = await target.catalog.read_configuration(target.identifier)
    if body.expected_revision and body.expected_revision != current.revision:
        raise _conflict()
    if not body.expected_revision and isinstance(current.configuration, SavedConfiguration):
        omitted = current.configuration.values.keys() - body.configuration.keys()
        if any(not field.required and field.name in omitted for field in current.fields):
            raise _conflict()
    return current


async def _payload(request: Request, target: Form | DownstreamConnectorUpdater) -> object:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if len(request.headers.getlist("content-type")) != 1 or media_type != "application/json":
        raise _invalid()
    try:
        if isinstance(target, PortableTarget):
            return await json_object(request, MAX_PORTABLE_BYTES, too_large_code="configuration_too_large")
        return decode_json_object(await request.body())
    except ValueError, RecursionError:
        raise _invalid() from None


async def _input(request: Request, target: Form) -> ConfigurationInput:
    try:
        candidate = ConfigurationInput.model_validate(await _payload(request, target))
        if not isinstance(target, NativeConfiguration) and any(not isinstance(value, str) for value in candidate.configuration.values()):
            raise _invalid()
        return candidate
    except ValueError, RecursionError:
        raise _invalid() from None


def _field_errors(target: NativeConfiguration, error: ValidationError) -> HTTPException:
    fields = target.definition.configuration_schema.model_fields
    details = []
    for issue in error.errors(include_input=False, include_context=False, include_url=False):
        location = issue["loc"]
        if len(location) != 1 or location[0] not in fields:
            return _invalid()
        missing = issue["type"] == "missing"
        details.append({
            "loc": location,
            "type": "missing" if missing else "value_error",
            "msg": "Field required" if missing else "Invalid configuration value",
        })
    return HTTPException(422, detail=details)


router.include_router(forms)
