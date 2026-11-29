from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from umbod.config import AppConfig

from umbod.core.capabilities.descriptions import (
    CapabilityDescriptionOverrideResolver,
    CapabilityDescriptionTargetNotFoundError,
    ClearCapabilityDescriptionOverride,
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    ConnectorKind,
    ConnectorKindMismatchError,
    OverrideRevisionConflictError,
    OverriddenCapabilityDescription,
    SetCapabilityDescriptionOverride,
)
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.identity.portable import managed_id_from_permission_id, portable_permission_id
from umbod.rest.authentication.deps import get_verified_access_claims
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.system_settings.dependencies import require_settings_administrator
from umbod.rest.capability_descriptions.dependencies import (
    get_override_store,
    get_resolver,
)
from umbod.rest.capability_descriptions.schemas import (
    CapabilityDescriptionResponse,
    OverriddenOverrideResponse,
    OverrideRequest,
    OverrideResponse,
    RevisionConflictResponse,
    SetOverrideRequest,
    SystemOverrideResponse,
)

router = APIRouter(
    prefix="/connector-capability-descriptions", tags=["connector-capability-descriptions"]
)
Resolver = Annotated[CapabilityDescriptionOverrideResolver, Depends(get_resolver)]
Store = Annotated[ConnectorCapabilityDescriptionOverrideStore, Depends(get_override_store)]


def _description_key(
    connector_kind: ConnectorKind,
    connector_id: str,
    request: Request,
    response: Response,
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> ConnectorCapabilityDescriptionKey:
    response.headers["Cache-Control"] = "no-store"
    if connector_kind == "portable":
        require_settings_administrator(request, config, get_verified_access_claims(request))
        try:
            managed_id = UUID(connector_id)
        except ValueError as error:
            raise HTTPException(status_code=404, detail="Connector not found") from error
        if connector_id != str(managed_id):
            raise HTTPException(status_code=404, detail="Connector not found")
        connector_id = portable_permission_id(managed_id)
    return ConnectorCapabilityDescriptionKey(kind=connector_kind, connector_id=connector_id)


DescriptionKey = Annotated[ConnectorCapabilityDescriptionKey, Depends(_description_key)]


@router.get("/{connector_kind}/{connector_id}")
async def get_capability_description(
    key: DescriptionKey,
    resolver: Resolver,
    store: Store,
) -> CapabilityDescriptionResponse:
    return await _response(key, resolver, store)


@router.put("/{connector_kind}/{connector_id}")
async def put_capability_description(
    key: DescriptionKey,
    request: OverrideRequest,
    resolver: Resolver,
    store: Store,
) -> CapabilityDescriptionResponse:
    try:
        if isinstance(request, SetOverrideRequest):
            await resolver.set(
                SetCapabilityDescriptionOverride(
                    key=key,
                    description=request.description,
                    expected_revision=request.expected_revision,
                )
            )
        else:
            await resolver.clear(
                ClearCapabilityDescriptionOverride(
                    key=key, expected_revision=request.expected_revision
                )
            )
        response = await _response(key, resolver, store)
        return response
    except OverrideRevisionConflictError as error:
        current = await _response(key, resolver, store)
        raise HTTPException(
            status_code=409,
            headers={"Cache-Control": "no-store"},
            detail=RevisionConflictResponse(
                code="capability_description_revision_conflict", current=current
            ).model_dump(),
        ) from error
    except (CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError) as error:
        raise HTTPException(status_code=404, detail="Connector not found") from error
    except ManagedCatalogUnavailable as error:
        raise HTTPException(status_code=503, detail="Connector catalog unavailable") from error


async def _response(
    key: ConnectorCapabilityDescriptionKey,
    resolver: CapabilityDescriptionOverrideResolver,
    store: ConnectorCapabilityDescriptionOverrideStore,
) -> CapabilityDescriptionResponse:
    try:
        base = await resolver.base_description(key)
        state = await store.get(key)
        effective = base
        override: OverrideResponse
        if isinstance(state, OverriddenCapabilityDescription):
            effective = state.description
            override = OverriddenOverrideResponse(
                state="overridden", description=state.description, revision=state.revision
            )
        else:
            override = SystemOverrideResponse(state="system", revision=state.revision)
        return CapabilityDescriptionResponse(
            connector_kind=key.kind,
            connector_id=(
                str(managed_id_from_permission_id(key.connector_id))
                if key.kind == "portable" else key.connector_id
            ),
            base_description=base,
            effective_description=effective,
            override=override,
        )
    except (CapabilityDescriptionTargetNotFoundError, ConnectorKindMismatchError) as error:
        raise HTTPException(status_code=404, detail="Connector not found") from error
    except ManagedCatalogUnavailable as error:
        raise HTTPException(status_code=503, detail="Connector catalog unavailable") from error
