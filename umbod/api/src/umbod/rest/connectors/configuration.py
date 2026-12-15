from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import TypeAdapter, ValidationError
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult as PortableCheck

from umbod.core.administrator.native_configuration import NativeConfiguration
from umbod.core.configuration import configuration_fields_from_schema
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorUpdater
from umbod.core.connectors.downstream_mcp.models import StaticBearerConnectorDefinition
from umbod.core.connectors.downstream_mcp.probe import DownstreamConnectorValidationError
from umbod.core.connectors.native.models import ConnectorConfigurationCheckResult
from umbod.core.connectors.portable.managed.catalog_models import (
    ConfigurationFieldRejection,
    ConfigurationRejection,
    ManagedConnectorConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import (
    MAX_CONFIGURATION_FIELDS,
    MAX_CONFIGURATION_VALUE_LENGTH,
)

from .configuration_dependencies import Factories, Form, get_configuration_form, get_configuration_writer
from .downstream_mcp.errors import present_downstream_mcp_error
from .downstream_mcp.presentation import configuration_response as downstream_response
from .downstream_mcp.schemas import (
    BearerConfigurationRequest,
    ConnectorConfigurationRequest,
    ConnectorConfigurationResponse as DownstreamResponse,
    NoAuthConfigurationRequest,
)
from .native.schemas import (
    ConnectorConfigurationConnectorSummary,
    ConnectorConfigurationPageResponse,
    ConnectorConfigurationSaveRequest,
    ConnectorConfigurationSaveResponse,
    ConnectorConfigurationSchemaResponse,
)
from .portable.dependencies import PortableTarget, portable_administration
from .portable.diagnostics import PortableRecheckDiagnostics
from .portable.models import ConfigurationInput, ConnectorConfigurationResponse as PortableResponse, configuration_response
from .portable.request_body import decode_json_object, json_object
from .portable.routes import PortableCatalogRoute


class ConfigurationRoute(PortableCatalogRoute):
    validation_error_code = "invalid_configuration_request"


router = APIRouter(
    prefix="/connectors/{connector_kind}/{connector_id}/configuration",
    tags=["connector configuration"], route_class=ConfigurationRoute,
)
FormAccess = Annotated[Form, Depends(get_configuration_form)]
Writer = Annotated[Form | DownstreamConnectorUpdater, Depends(get_configuration_writer)]
_NATIVE = TypeAdapter(ConnectorConfigurationSaveRequest)
_DOWNSTREAM = TypeAdapter(ConnectorConfigurationRequest)
_MAX_PORTABLE_BYTES = MAX_CONFIGURATION_FIELDS * (12 * MAX_CONFIGURATION_VALUE_LENGTH + 320) + 1024
_FORM_INPUTS = (ConnectorConfigurationSaveRequest, ConfigurationInput)


def _body(*models: type) -> dict[str, object]:
    schema = {"anyOf": [model.model_json_schema() for model in models]}
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


@router.get("")
async def read_configuration(target: FormAccess) -> ConnectorConfigurationPageResponse | PortableResponse:
    if isinstance(target, PortableTarget):
        return configuration_response(await target.catalog.read_configuration(target.identifier))
    metadata = target.definition.metadata
    return ConnectorConfigurationPageResponse(
        connector=ConnectorConfigurationConnectorSummary(id=metadata.id, display_name=metadata.display_name),
        schema=ConnectorConfigurationSchemaResponse(
            fields=configuration_fields_from_schema(target.definition.configuration_schema)
        ),
        configuration=await target.read(),
    )


@router.post("/validations", openapi_extra=_body(*_FORM_INPUTS))
async def check_configuration(
    target: FormAccess, request: Request, factories: Factories,
) -> ConnectorConfigurationCheckResult:
    if isinstance(target, NativeConfiguration):
        values = await _native_input(request)
        try:
            return await target.check(values)
        except ValidationError as error:
            raise _field_errors(error) from None
    administration = await portable_administration(target.catalog, factories, request)
    checked = await administration.check_configuration(target.identifier, await _portable_input(request))
    if not isinstance(checked, PortableCheck):
        raise _rejection(checked)
    return ConnectorConfigurationCheckResult.model_validate(checked.model_dump())


@router.put("", openapi_extra=_body(*_FORM_INPUTS, NoAuthConfigurationRequest, BearerConfigurationRequest))
async def save_configuration(
    connector_id: str, target: Writer, request: Request, factories: Factories, diagnostics: PortableRecheckDiagnostics,
) -> ConnectorConfigurationSaveResponse | PortableResponse | DownstreamResponse:
    if isinstance(target, NativeConfiguration):
        values = await _native_input(request)
        try:
            masked = await target.save(values)
        except ValidationError as error:
            raise _field_errors(error) from None
        return ConnectorConfigurationSaveResponse(connector_id=connector_id, status="configured", configuration=masked)
    if isinstance(target, PortableTarget):
        administration = await portable_administration(target.catalog, factories, request)
        updated = await target.catalog.replace_configuration(target.identifier, await _portable_input(request))
        if not isinstance(updated, ManagedConnectorConfiguration):
            raise _rejection(updated)
        if await administration.recheck_published_configuration(target.identifier) == "unavailable":
            diagnostics.report_unavailable()
        return configuration_response(updated)
    body = await _input(request, _DOWNSTREAM)
    try:
        updated_definition = await target.configure(
            connector_id, body.endpoint_url,
            authentication=body if isinstance(body, BearerConfigurationRequest) else "none",
            replacement_token=body.bearer_token or "",
        )
    except (DownstreamConnectorNotFoundError, DownstreamConnectorValidationError, ValueError) as error:
        raise present_downstream_mcp_error(error) from None
    return downstream_response(updated_definition, isinstance(updated_definition, StaticBearerConnectorDefinition))


async def _input[T](request: Request, adapter: TypeAdapter[T]) -> T:
    content_types = request.headers.getlist("content-type")
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if len(content_types) != 1 or not media_type.startswith("application/") or not (
        media_type == "application/json" or media_type.endswith("+json")
    ):
        raise HTTPException(422, detail={"code": "invalid_configuration_request"})
    try:
        return adapter.validate_python(decode_json_object(await request.body()))
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_configuration_request"}) from None


async def _native_input(request: Request) -> dict[str, object]:
    return (await _input(request, _NATIVE)).configuration


async def _portable_input(request: Request) -> dict[str, object]:
    try:
        return ConfigurationInput.model_validate(await json_object(
            request, _MAX_PORTABLE_BYTES, too_large_code="configuration_too_large",
        )).configuration
    except ValueError, RecursionError:
        raise HTTPException(422, detail={"code": "invalid_configuration"}) from None


def _rejection(rejection: ConfigurationRejection) -> HTTPException:
    if isinstance(rejection, ConfigurationFieldRejection):
        return HTTPException(422, detail={"code": rejection.code, "field": rejection.field_name})
    return HTTPException(422, detail={"code": "unknown_field"})


def _field_errors(error: ValidationError) -> HTTPException:
    details = error.errors(include_input=False, include_context=False, include_url=False)
    for detail in details:
        if detail["type"] in {"value_error", "assertion_error"}:
            detail["msg"] = "Invalid configuration value"
    return HTTPException(422, detail=details)
