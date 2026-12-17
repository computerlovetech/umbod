from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller, PersonalConnectorInventory
from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.infrastructure import open_personal_refresh_service
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores

from .dependencies import Factories, get_personal_caller, get_personal_connector_inventory
from .oauth_dependencies import oauth_clock, require_personal_oauth
from .oauth_diagnostics import get_oauth_failure_observer


async def get_personal_refresh_service(
    enabled: Annotated[None, Depends(require_personal_oauth)],
    caller: Annotated[PersonalCaller, Depends(get_personal_caller)],
    inventory: Annotated[PersonalConnectorInventory, Depends(get_personal_connector_inventory)],
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
    factories: Factories,
    failures: Annotated[PersonalOAuthFailureObserver, Depends(get_oauth_failure_observer)],
) -> AsyncIterator[PersonalRefreshService]:
    del enabled
    async with open_personal_refresh_service(caller, inventory, stores, factories.settings, oauth_clock, failures) as service:
        yield service
