from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends

from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.callback import CallbackURLPolicy
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.factory import configured_personal_oauth_refresh_provider
from umbod.core.connectors.downstream_mcp.personal.connections import PersonalCaller, PersonalConnectorInventory
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import (
    PersonalOAuthRefreshProvider,
    PersonalRefreshService,
)
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_stores

from .dependencies import Factories, get_personal_connector_inventory, get_personal_caller
from .oauth_diagnostics import get_oauth_failure_observer
from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from .oauth_dependencies import get_personal_callback_policy, oauth_clock, require_personal_oauth


async def get_personal_refresh_provider(
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
    enabled: Annotated[None, Depends(require_personal_oauth)],
    callback_policy: Annotated[CallbackURLPolicy, Depends(get_personal_callback_policy)],
    factories: Factories,
) -> AsyncIterator[PersonalOAuthRefreshProvider]:
    del enabled
    async with configured_personal_oauth_refresh_provider(
        callback_policy, stores.personal_oauth_applications, require_public_ip=factories.settings.mcp.require_public_ip,
    ) as provider:
        yield provider


async def get_personal_refresh_service(
    caller: Annotated[PersonalCaller, Depends(get_personal_caller)],
    inventory: Annotated[PersonalConnectorInventory, Depends(get_personal_connector_inventory)],
    stores: Annotated[DownstreamMcpStores, Depends(get_downstream_stores)],
    provider: Annotated[PersonalOAuthRefreshProvider, Depends(get_personal_refresh_provider)],
    failures: Annotated[PersonalOAuthFailureObserver, Depends(get_oauth_failure_observer)],
) -> PersonalRefreshService:
    return PersonalRefreshService(caller, inventory, stores.personal_refresh, provider, oauth_clock, failures=failures)
