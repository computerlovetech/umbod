from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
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
from umbod.core.connectors.downstream_mcp.personal.oauth.administration import PersonalOAuthAdministration, SetupOutcome
from umbod.core.connectors.downstream_mcp.personal.oauth.configuration import PersonalOAuthConfigurationQuery
from umbod.core.connectors.downstream_mcp.personal.oauth.diagnostics import PersonalOAuthFailureObserver
from umbod.core.connectors.downstream_mcp.personal.oauth.refresh import PersonalRefreshService
from umbod.core.connectors.downstream_mcp.personal.oauth.setup import (
    PersonalOAuthSetupProvider,
    PersonalOAuthSetupQuery,
    PersonalOAuthSetupService,
    PersonalOAuthSetupStore,
)
from umbod.core.connectors.downstream_mcp.personal.oauth.setup.state import PersonalOAuthSnapshot
from umbod.core.connectors.downstream_mcp.stores import DownstreamMcpStores
from umbod.core.connectors.downstream_mcp.stores.personal_oauth_setup import setup_clock
from umbod.core.diagnostics import CorrelatedFailureContext, NoFailureContext
from umbod.core.permissions import GroupPermissionStore
from umbod.tracing import current_trace


def oauth_correlation() -> CorrelatedFailureContext | NoFailureContext:
    active = current_trace()
    return CorrelatedFailureContext(active.trace_id, active.span_id) if active else NoFailureContext()


def personal_callback_policy(settings: AppConfig) -> CallbackURLPolicy:
    return CallbackURLPolicy.LOCAL_DEVELOPMENT if local_personal_identity_enabled(personal_identity_policy_from_app_config(settings)) else CallbackURLPolicy.STRICT


SetupProviderFactory = Callable[[], AbstractAsyncContextManager[PersonalOAuthSetupProvider]]


def create_personal_oauth_administration[T](
    *,
    store: PersonalOAuthSetupStore,
    enabled: bool,
    redirect_uri: str,
    provider: SetupProviderFactory,
    failures: PersonalOAuthFailureObserver,
    present: Callable[[PersonalOAuthSnapshot, SetupOutcome], Awaitable[T]],
) -> PersonalOAuthAdministration[T]:
    @asynccontextmanager
    async def service() -> AsyncIterator[PersonalOAuthSetupService]:
        async with provider() as opened:
            yield PersonalOAuthSetupService(store, opened, failures, setup_clock)

    def query(connector_id: str) -> PersonalOAuthSetupQuery | PersonalOAuthConfigurationQuery:
        if not enabled:
            return PersonalOAuthConfigurationQuery(connector_id=connector_id)
        return PersonalOAuthSetupQuery(connector_id=connector_id, redirect_uri=redirect_uri)

    return PersonalOAuthAdministration(store, service, failures, query, present)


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
