from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from umbod.core.connectors.downstream_mcp.management import utc_clock
from umbod.core.connectors.downstream_mcp.personal.connections import (
    PersonalAuthorizationHealth,
    PersonalAuthorizationHealthQuery,
    PersonalAuthorizationHealthStore,
    PersonalCaller,
    PersonalConnectionKey,
    PersonalConnectorInventory,
    PersonalConnectorQuery,
    PersonalConnectorUnavailable,
)
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores

from .dependencies import get_personal_connector_inventory, get_personal_caller


router = APIRouter(prefix="/connectors/mcp", tags=["personal-mcp-connections"])


def get_personal_authorization_health(
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
) -> PersonalAuthorizationHealthStore:
    return stores.personal_authorization_health


@router.get("/{connector_id}/authorization", response_model=PersonalAuthorizationHealth)
async def get_personal_authorization(
    connector_id: str,
    response: Response,
    inventory: Annotated[PersonalConnectorInventory, Depends(get_personal_connector_inventory)],
    caller: Annotated[PersonalCaller, Depends(get_personal_caller)],
    health: Annotated[PersonalAuthorizationHealthStore, Depends(get_personal_authorization_health)],
) -> PersonalAuthorizationHealth:
    response.headers["Cache-Control"] = "no-store"
    connector_query = PersonalConnectorQuery(connector_id=connector_id)
    health_query = PersonalAuthorizationHealthQuery(
        key=PersonalConnectionKey(principal=caller.principal, connector_id=connector_id),
        now=utc_clock(),
    )
    try:
        await inventory.get(connector_query)
        return await health.get(health_query)
    except PersonalConnectorUnavailable:
        raise HTTPException(status_code=404, detail={"code": "personal_connector_not_found"}, headers={"Cache-Control": "no-store"}) from None
    except Exception:
        failure = HTTPException(status_code=503, detail={"code": "personal_authorization_health_unavailable"}, headers={"Cache-Control": "no-store"})
    raise failure
