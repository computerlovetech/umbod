from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import TypeAdapter, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult as PortableCheck

from umbod.core.administrator.native_configuration import ConfigurationConflict, NativeConfiguration
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection,
    ConfigurationRejection,
    ManagedConnectorConfiguration,
    SavedConfiguration,
    StaleConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import (
    MAX_CONFIGURATION_FIELDS,
    MAX_CONFIGURATION_VALUE_LENGTH,
)

from .configuration_contract import (
    ConfigurationConflictResponse, ConfigurationInput, ConfigurationResponse, ConfigurationValidationResponse,
    downstream_response, native_response, native_schema, portable_response,
)
from .configuration_dependencies import Factories, Form, get_configuration_form, get_configuration_writer
from .downstream_mcp.errors import present_downstream_mcp_error
from .downstream_mcp.schemas import BearerConfigurationRequest, ConnectorConfigurationRequest
from .portable.dependencies import PortableTarget, portable_administration
from .portable.diagnostics import PortableRecheckDiagnostics
from .portable.request_body import decode_json_object, json_object
from .portable.routes import PortableCatalogRoute


class ConfigurationRoute(PortableCatalogRoute):
    validation_error_code = "invalid_configuration_request"


router = APIRouter(
    prefix="/connectors/{connector_kind}/{connector_id}/configuration",
    tags=["connector configuration"], route_class=ConfigurationRoute,
    responses={
        409: {"model": ConfigurationConflictResponse, "description": "Configuration changed, unsupported or unavailable for this operation"},
        422: {"model": ConfigurationValidationResponse, "description": "Invalid request, field constraints or connection settings"},
    },
)
FormAccess = Annotated[Form, Depends(get_configuration_form)]
Writer = Annotated[Form | DownstreamConnectorUpdater, Depends(get_configuration_writer)]
_DOWNSTREAM = TypeAdapter(ConnectorConfigurationRequest)
_MAX_PORTABLE_BYTES = MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024
_BODY = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": ConfigurationInput.model_json_schema()},
}}}


def _invalid() -> HTTPException:
    return HTTPException(422, detail={"code": "invalid_configuration_request"})


def _conflict() -> HTTPException:
    return HTTPException(409, detail={"code": "configuration_changed"})


@router.get("")
async def read_configuration(target: FormAccess) -> ConfigurationResponse:
    if isinstance(target, PortableTarget):
        return portable_response(await target.catalog.read_configuration(target.identifier))
    try:
        return native_response(target, native_schema(target.definition.configuration_schema), await target.read())
    except ConfigurationConflict:
        raise _conflict() from None


@router.post("/validations", openapi_extra=_BODY)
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
            raise _field_errors(error) from None
    administration = await portable_administration(target.catalog, factories, request)
    await _portable_revision(target, body)
    checked = await administration.check_configuration(target.identifier, body.configuration)
    if not isinstance(checked, PortableCheck):
        raise _rejection(checked)
    return ConnectorConfigurationCheckResult.model_validate(checked.model_dump())


@router.put("", openapi_extra=_BODY)
async def save_configuration(
    connector_id: str, target: Writer, request: Request, factories: Factories, diagnostics: PortableRecheckDiagnostics,
) -> ConfigurationResponse:
    body = await _input(request, target)
    if isinstance(target, NativeConfiguration):
        _validate_native(target, body)
        try:
            saved = await target.save(body.configuration, body.expected_revision)
        except ConfigurationConflict:
            raise _conflict() from None
        except ValidationError as error:
            raise _field_errors(error) from None
        return native_response(target, native_schema(target.definition.configuration_schema), saved)
    if isinstance(target, PortableTarget):
        administration = await portable_administration(target.catalog, factories, request)
        revision = await _portable_revision(target, body)
        try:
            updated = await target.catalog.replace_if_current(
                target.identifier, body.configuration, expected_revision=revision,
            )
        except StaleConfiguration:
            raise _conflict() from None
        if not isinstance(updated, ManagedConnectorConfiguration):
            raise _rejection(updated)
        if await administration.recheck_published_configuration(target.identifier) == "unavailable":
            diagnostics.report_unavailable()
        return portable_response(updated)
    return await _save_downstream(target, connector_id, body)


async def _save_downstream(
    target: DownstreamConnectorUpdater, connector_id: str, candidate: ConfigurationInput,
) -> ConfigurationResponse:
    if candidate.expected_revision:
        raise _invalid()
    try:
        body = _DOWNSTREAM.validate_python(candidate.configuration)
    except ValidationError:
        raise _invalid() from None
    if body.bearer_token is not None:
        _require_replacement(body.bearer_token)
    try:
        updated = await target.configure(
            connector_id, body.endpoint_url,
            authentication=body if isinstance(body, BearerConfigurationRequest) else "none",
            replacement_token=body.bearer_token or "",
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


async def _portable_revision(target: PortableTarget, body: ConfigurationInput) -> str:
    current = await target.catalog.read_configuration(target.identifier)
    if body.expected_revision and body.expected_revision != current.revision:
        raise _conflict()
    if not body.expected_revision and isinstance(current.configuration, SavedConfiguration):
        omitted = current.configuration.values.keys() - body.configuration.keys()
        if any(not field.required and field.name in omitted for field in current.fields):
            raise _conflict()
    return current.revision


async def _input(request: Request, target: Form | DownstreamConnectorUpdater) -> ConfigurationInput:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if len(request.headers.getlist("content-type")) != 1 or media_type != "application/json":
        raise _invalid()
    try:
        if isinstance(target, PortableTarget):
            data = await json_object(request, _MAX_PORTABLE_BYTES, too_large_code="configuration_too_large")
        else:
            data = decode_json_object(await request.body())
        candidate = ConfigurationInput.model_validate(data)
        if not isinstance(target, NativeConfiguration) and any(not isinstance(value, str) for value in candidate.configuration.values()):
            raise _invalid()
        return candidate
    except ValueError, RecursionError:
        raise _invalid() from None


def _rejection(rejection: ConfigurationRejection) -> HTTPException:
    if isinstance(rejection, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": rejection.code, "field": rejection.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})


def _field_errors(error: ValidationError) -> HTTPException:
    details = error.errors(include_input=False, include_context=False, include_url=False)
    for detail in details:
        if detail["type"] not in {"missing", "string_type", "string_too_short", "string_too_long", "literal_error"}:
            detail["msg"] = "Invalid configuration value"
    return HTTPException(422, detail=details)
