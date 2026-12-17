from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from umbod.core.administrator.connector_configuration.models import SetToolExposure
from umbod.core.system_settings.provider_exposure import ExposureRejection, InternalExposureSettings
from umbod.core.tool_exposure import CONFIGURABLE_INTERNAL_PROVIDERS, ExposureMode, ExposureState, InternalProvider
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import decode_json_object
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories

from .dependencies import AdministratorRole, AuthorizedSettings, require_settings_administrator
from .route_policy import SystemSettingsRoute

router = APIRouter(prefix="/internal-providers", route_class=SystemSettingsRoute)


class InternalProviderResponse(Model):
    name: InternalProvider
    key: str
    display_name: str
    modes: tuple[ExposureMode, ...]
    group_overrides: bool


class InternalProvidersResponse(Model):
    providers: list[InternalProviderResponse]


class ExposureResponse(Model):
    exposure: ExposureState


def internal_exposure_settings(
    actor: Annotated[AdministratorRole, Depends(require_settings_administrator)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> AuthorizedSettings[InternalExposureSettings]:
    runtime = factories.persistence_runtime
    return AuthorizedSettings(actor, InternalExposureSettings(runtime.database), runtime.readiness)


ExposureAccess = Annotated[AuthorizedSettings[InternalExposureSettings], Depends(internal_exposure_settings)]


@router.get("", dependencies=[Depends(require_settings_administrator)])
async def list_internal_providers() -> InternalProvidersResponse:
    return InternalProvidersResponse(providers=[
        InternalProviderResponse.model_validate(provider, from_attributes=True)
        for provider in CONFIGURABLE_INTERNAL_PROVIDERS.values()
    ])


@router.get("/{name}/exposure")
async def read_exposure(name: InternalProvider, access: ExposureAccess) -> ExposureResponse:
    await access.ensure_ready()
    return ExposureResponse(exposure=await access.service.read(name))


@router.patch("/{name}/exposure")
async def update_exposure(
    request: Request, name: InternalProvider, access: ExposureAccess, command: SetToolExposure,
) -> ExposureResponse:
    await access.ensure_ready()
    try:
        decode_json_object(await request.body())
    except ValueError:
        raise HTTPException(422, detail={"code": "invalid_exposure_request"}) from None
    result = await access.service.update(name, command.expected_revision, command.policy)
    if isinstance(result, ExposureRejection):
        if result.code == "tool_exposure_revision_conflict":
            current = await access.service.read(name)
            raise HTTPException(409, detail={"code": result.code, "current": current.model_dump()})
        raise HTTPException(422, detail={"code": result.code})
    return ExposureResponse(exposure=result)
