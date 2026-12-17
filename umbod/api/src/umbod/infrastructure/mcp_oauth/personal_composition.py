from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

from umbod.config.app import AppConfig
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionOverrideStore
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth.callback import CallbackURLPolicy
from umbod.core.connectors.downstream_mcp.adapters.settings import personal_identity_policy_from_app_config
from umbod.core.connectors.downstream_mcp.personal.connections.development_identity import local_personal_identity_enabled
from umbod.core.connectors.downstream_mcp.adapters.personal_oauth import factory as oauth_providers
from umbod.core.connectors.downstream_mcp.personal.connections import (
    PersonalCaller,
    PersonalConnectionService,
    PersonalConnectorInventory,
    PersonalConnectorInventoryService,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.core.diagnostics import CorrelatedFailureContext, NoFailureContext
from umbod.core.permissions import GroupPermissionStore
from umbod.tracing import current_trace


def oauth_correlation() -> CorrelatedFailureContext | NoFailureContext:
    active = current_trace()
    return CorrelatedFailureContext(active.trace_id, active.span_id) if active else NoFailureContext()


def personal_callback_policy(settings: AppConfig) -> CallbackURLPolicy:
    return CallbackURLPolicy.LOCAL_DEVELOPMENT if local_personal_identity_enabled(personal_identity_policy_from_app_config(settings)) else CallbackURLPolicy.STRICT


def create_personal_connector_inventory(
    caller: PersonalCaller,
    stores: DownstreamMcpStores,
    permissions: GroupPermissionStore,
    descriptions: ConnectorCapabilityDescriptionOverrideStore,
) -> PersonalConnectorInventory:
    return PersonalConnectorInventoryService(
        definitions=stores.definitions,
        publishing=stores.publishing,
        permissions=permissions,
        groups=caller.groups,
        connections=PersonalConnectionService(caller, stores.personal_connections),
        descriptions=descriptions,
    )


@asynccontextmanager
async def open_personal_refresh_service(
    caller: PersonalCaller,
    inventory: PersonalConnectorInventory,
    stores: DownstreamMcpStores,
    settings: AppConfig,
    clock: Callable[[], datetime],
    failures: PersonalOAuthFailureObserver,
) -> AsyncIterator[PersonalRefreshService]:
    async with oauth_providers.configured_personal_oauth_refresh_provider(
        personal_callback_policy(settings), stores.personal_oauth_applications, require_public_ip=settings.mcp.require_public_ip,
    ) as provider:
        yield PersonalRefreshService(caller, inventory, stores.personal_refresh, provider, clock, failures=failures)
