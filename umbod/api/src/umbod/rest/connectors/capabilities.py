from dataclasses import replace
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from umbod.config import AppConfig
from umbod.core.administrator.capabilities import (
    Capabilities,
    CapabilityManagement,
    CapabilitySelection,
    Description,
    Section,
)
from umbod.core.administrator.capability_catalog import (
    CapabilityCatalog,
    NativeConnectorNotFound,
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
from umbod.core.connectors.portable.managed.administration import (
    ManagedPortableAdministration,
    PortableRuntimeDiagnostic,
)
from umbod.core.invocation import ConnectorInvocationPolicyRevisionConflict
from umbod.core.publishing import ConnectorPublishingStore
from umbod.rest.authentication.deps import get_verified_access_claims
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import require_settings_administrator

from .capability_catalog import get_capability_catalog
from .dependencies import get_connector_publishing_store
from .invocation_policy import invocation_policy_conflict_response
from .portable.dependencies import (
    get_portable_connector_administration,
    get_portable_http_authentication,
    get_portable_http_target_reader,
)
from .portable.routes import PortableCatalogRoute
from .schemas import ConnectorToolInvocationPolicyConflictResponse


class DescriptionConflict(TypedDict):
    code: Literal["capability_description_revision_conflict"]
    current: Description


class RuntimeConflict(TypedDict):
    code: Literal["portable_runtime_not_eligible"]
    reason: PortableRuntimeDiagnostic


class CapabilityConflictDetail(TypedDict):
    detail: DescriptionConflict | RuntimeConflict


class CapabilityRoute(PortableCatalogRoute):
    validation_error_code = "invalid_capability_request"


router = APIRouter(prefix="/connectors", tags=["connector capabilities"], route_class=CapabilityRoute)
_PATH = "/{connector_kind}/{connector_id}/capabilities"
_COMMON: frozenset[Section] = frozenset({"tools", "description"})
_ALL: frozenset[Section] = _COMMON | {"prompts", "resources"}
_NOT_FOUND = (NativeConnectorNotFound, DownstreamConnectorNotFoundError, CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError)


def get_selection(
    connector_kind: ConnectorKind, connector_id: str, request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    include: Annotated[list[Section], Query(default_factory=list)],
) -> CapabilitySelection:
    supported = _ALL
    if connector_kind == "portable":
        require_settings_administrator(request, config, get_verified_access_claims(request))
        try:
            if str(UUID(connector_id)) != connector_id:
                raise ValueError
        except ValueError:
            raise HTTPException(404, detail="Connector not found") from None
        supported = _COMMON
    if not connector_id.strip() or connector_id.strip() != connector_id:
        raise HTTPException(404, detail="Connector not found")
    if set(include) - supported or len(set(include)) != len(include):
        raise HTTPException(422, detail={"code": "invalid_capability_projection"})
    return CapabilitySelection(connector_kind, connector_id, frozenset(include) or supported)


async def get_management(
    request: Request,
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
    catalog: Annotated[CapabilityCatalog, Depends(get_capability_catalog)],
    publishing: Annotated[ConnectorPublishingStore, Depends(get_connector_publishing_store)],
) -> CapabilityManagement:
    database = factories.persistence_runtime.database
    descriptions = await factories.connector_capability_description_override_store.create()

    async def portable() -> ManagedPortableAdministration:
        return await get_portable_connector_administration(
            catalog.portable, get_portable_http_target_reader(database),
            get_portable_http_authentication(database, factories), factories, request,
        )

    return CapabilityManagement(catalog, descriptions, CapabilityMutation(database, descriptions), publishing, portable)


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
async def patch_capabilities(selection: Selection, patch: CapabilityPatch, management: Management) -> Capabilities | JSONResponse:
    try:
        result = await management.patch(selection, patch)
    except _NOT_FOUND:
        raise HTTPException(404, detail="Connector not found") from None
    if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
        return invocation_policy_conflict_response(result)
    if isinstance(result, ConfigurationRejected):
        code = result.error.code
        if code == "revision_conflict":
            current = await read_capabilities(replace(selection, include=frozenset({"description"})), management)
            raise HTTPException(409, detail={
                "code": "capability_description_revision_conflict", "current": current.model_dump()["description"],
            })
        status = 404 if code in {"capability_not_found", "portable_tool_not_found"} else 422
        raise HTTPException(status, detail={"code": code})
    return result
