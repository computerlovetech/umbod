from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Query, Request

from umbod.core.administrator.connector_configuration.models import SetToolExposure
from umbod.core.system_settings.provider_exposure import ExposureRejection, InternalExposureSettings
from umbod.core.tool_exposure import ExposureState, InternalProvider
from umbod.proxies import Model
from umbod.rest.connectors.portable.request_body import decode_json_object
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories


class ExposureResponse(Model):
    exposure: ExposureState


def internal_exposure_settings(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> InternalExposureSettings:
    return InternalExposureSettings(factories.persistence_runtime.database)


def _default_section() -> Literal["settings"]:
    return "settings"


SettingsSection = Annotated[Literal["exposure", "settings"], Query(default_factory=_default_section)]
ExposureSettings = Annotated[InternalExposureSettings, Depends(internal_exposure_settings)]


async def update_exposure(
    request: Request, settings: InternalExposureSettings, provider: InternalProvider, command: SetToolExposure,
) -> ExposureResponse:
    try:
        decode_json_object(await request.body())
    except ValueError:
        raise HTTPException(422, detail={"code": "invalid_exposure_request"}) from None
    result = await settings.update(provider, command.expected_revision, command.policy)
    if isinstance(result, ExposureRejection):
        if result.code == "tool_exposure_revision_conflict":
            current = await settings.read(provider)
            raise HTTPException(409, detail={"code": result.code, "current": current.model_dump()})
        raise HTTPException(422, detail={"code": result.code})
    return ExposureResponse(exposure=result)
