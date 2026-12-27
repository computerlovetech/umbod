from dataclasses import replace
from typing import Annotated, Literal, TypedDict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from umbod.config import AppConfig
from umbod.core.administrator.connector_configuration.capabilities import (
    Capabilities,
    CapabilityManagement,
    CapabilitySelection,
    Description,
    Section,
)
from umbod.core.administrator.connector_configuration.capability_catalog import (
    CapabilityCatalog,
)
from umbod.core.administrator.connector_configuration.capability_mutation import (
    CapabilityMutation,
)
from umbod.core.administrator.connector_configuration.models import CapabilityPatch
from umbod.core.administrator.connector_configuration.results import (
    ConfigurationRejected,
)
from umbod.core.capabilities.descriptions import (
    CapabilityDescriptionTargetNotFoundError,
    ConnectorKind,
    ConnectorKindMismatchError,
)
from umbod.core.connectors.downstream_mcp.errors import DownstreamConnectorNotFoundError
from umbod.core.connectors.sdk.managed.administration import (
    ManagedSdkAdministration,
    SdkRuntimeDiagnostic,
)
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict
from umbod.core.publishing import ConnectorPublishingStore
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults, ExposureState
from umbod.rest.authentication.deps import get_verified_access_claims
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import require_settings_administrator

from .capability_catalog import get_capability_catalog
from .dependencies import get_connector_publishing_store
from .invocation_policy import invocation_policy_conflict_response
from .sdk.dependencies import (
    canonical_managed_id,
    sdk_administration,
)
from .sdk.request_body import decode_json_object
from .sdk.routes import SdkCatalogRoute
from .schemas import ConnectorToolInvocationPolicyConflictResponse


class DescriptionConflict(TypedDict):
    code: Literal["capability_description_revision_conflict"]
    current: Description


class ExposureConflict(TypedDict):
    code: Literal["tool_exposure_revision_conflict"]
    current: ExposureState


class RuntimeConflict(TypedDict):
    code: Literal["sdk_runtime_not_eligible"]
    reason: SdkRuntimeDiagnostic


class CapabilityConflictDetail(TypedDict):
    detail: DescriptionConflict | RuntimeConflict | ExposureConflict


class CapabilityRoute(SdkCatalogRoute):
    validation_error_code = "invalid_capability_request"


router = APIRouter(prefix="/connectors", tags=["connector capabilities"], route_class=CapabilityRoute)
_PATH = "/{connector_kind}/{connector_id}/capabilities"
_ALL: frozenset[Section] = frozenset({"tools", "prompts", "resources", "description", "exposure"})
_NOT_FOUND = (DownstreamConnectorNotFoundError, CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError)


def get_selection(
    connector_kind: ConnectorKind, connector_id: str, request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    include: Annotated[list[Section], Query(default_factory=list)],
) -> CapabilitySelection:
    if connector_kind == "sdk":
        require_settings_administrator(request, config, get_verified_access_claims(request))
        try:
            canonical_managed_id(connector_id)
        except ManagedConnectorNotFound:
            raise HTTPException(404, detail="Connector not found") from None
    if not connector_id.strip() or connector_id.strip() != connector_id:
        raise HTTPException(404, detail="Connector not found")
    if len(set(include)) != len(include):
        raise HTTPException(422, detail={"code": "invalid_capability_projection"})
    return CapabilitySelection(connector_kind, connector_id, frozenset(include) or _ALL - {"exposure"})


async def get_management(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    catalog: Annotated[CapabilityCatalog, Depends(get_capability_catalog)],
    publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)],
) -> CapabilityManagement:
    database = factories.persistence_runtime.database
    defaults = ExposureDefaults(config.mcp.tool_exposure_default_mode)
    descriptions = await factories.connector_capability_description_override_store.create()

    async def sdk() -> ManagedSdkAdministration:
        return await sdk_administration(catalog.sdk, factories, request)

    return CapabilityManagement(
        catalog, descriptions, CapabilityMutation(database, descriptions, defaults), publishing, sdk,
        ExposureStore(database, defaults),
    )


Selection = Annotated[CapabilitySelection, Depends(get_selection)]
Management = Annotated[CapabilityManagement, Depends(get_management)]


@router.get(_PATH, response_model_exclude_unset=True)
async def read_capabilities(selection: Selection, management: Management) -> Capabilities:
    try:
        return await management.read(selection)
    except _NOT_FOUND:
        raise HTTPException(404, detail="Connector not found") from None


@router.patch(
    _PATH, response_model=Capabilities, response_model_exclude_unset=True,
    responses={409: {
        "model": ConnectorToolInvocationPolicyConflictResponse | CapabilityConflictDetail,
        "description": "Policy, description or runtime conflict",
    }},
)
async def patch_capabilities(
    selection: Selection, patch: CapabilityPatch, management: Management, request: Request,
) -> Capabilities | JSONResponse:
    try:
        decode_json_object(await request.body())
    except ValueError:
        raise HTTPException(422, detail={"code": "invalid_capability_request"}) from None
    try:
        result = await management.patch(selection, patch)
    except _NOT_FOUND:
        raise HTTPException(404, detail="Connector not found") from None
    if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
        return invocation_policy_conflict_response(result)
    if isinstance(result, ConfigurationRejected):
        code = result.error.code
        if code == "tool_exposure_revision_conflict":
            current = await read_capabilities(replace(selection, include=frozenset({"exposure"})), management)
            raise HTTPException(409, detail={"code": code, "current": current.model_dump()["exposure"]})
        if code == "revision_conflict":
            current = await read_capabilities(replace(selection, include=frozenset({"description"})), management)
            raise HTTPException(409, detail={
                "code": "capability_description_revision_conflict", "current": current.model_dump()["description"],
            })
        status = 404 if code == "capability_not_found" else 422
        raise HTTPException(status, detail={"code": code})
    return result
