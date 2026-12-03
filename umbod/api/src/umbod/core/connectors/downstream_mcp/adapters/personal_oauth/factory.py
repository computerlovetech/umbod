from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from umbod.core.network import McpAddressPolicy, checked_http_connection_pool

from ...management import utc_clock
from ...personal.oauth.applications import PersonalOAuthApplicationStore
from ...personal.oauth.authorization import PersonalOAuthProvider
from ...personal.oauth.metadata import PersonalOAuthMetadataProvider
from ...personal.oauth.refresh import PersonalOAuthRefreshProvider
from ...personal.oauth.setup import PersonalOAuthSetupProvider
from .callback import CallbackURLPolicy
from .metadata import DiscoveredPersonalOAuthMetadataProvider
from .network import SafeOAuthHttpTransport
from .provider import DiscoveredPersonalOAuthProvider
from .refresh import StoredPersonalOAuthRefreshProvider
from .setup import DiscoveredPersonalOAuthSetupProvider


@asynccontextmanager
async def _open_oauth_http_transport(require_public_ip: bool) -> AsyncIterator[SafeOAuthHttpTransport]:
    address_policy = McpAddressPolicy(require_public_ip=require_public_ip)
    async with checked_http_connection_pool(max_connections=10, validate_address=address_policy.validate) as pool:
        yield SafeOAuthHttpTransport(pool=pool, address_policy=address_policy)


@asynccontextmanager
async def configured_personal_oauth_metadata_provider(*, require_public_ip: bool) -> AsyncIterator[PersonalOAuthMetadataProvider]:
    async with _open_oauth_http_transport(require_public_ip) as transport:
        yield DiscoveredPersonalOAuthMetadataProvider(transport)


@asynccontextmanager
async def configured_personal_oauth_provider(
    callback_policy: CallbackURLPolicy, applications: PersonalOAuthApplicationStore, *, require_public_ip: bool,
) -> AsyncIterator[PersonalOAuthProvider]:
    async with _open_oauth_http_transport(require_public_ip) as transport:
        yield DiscoveredPersonalOAuthProvider(callback_policy=callback_policy, transport=transport, applications=applications, clock=utc_clock)


@asynccontextmanager
async def configured_personal_oauth_setup_provider(
    callback_policy: CallbackURLPolicy, *, require_public_ip: bool,
) -> AsyncIterator[PersonalOAuthSetupProvider]:
    async with _open_oauth_http_transport(require_public_ip) as transport:
        yield DiscoveredPersonalOAuthSetupProvider(callback_policy=callback_policy, transport=transport)


@asynccontextmanager
async def configured_personal_oauth_refresh_provider(
    callback_policy: CallbackURLPolicy, applications: PersonalOAuthApplicationStore, *, require_public_ip: bool,
) -> AsyncIterator[PersonalOAuthRefreshProvider]:
    async with _open_oauth_http_transport(require_public_ip) as transport:
        yield StoredPersonalOAuthRefreshProvider(callback_policy=callback_policy, transport=transport, applications=applications, clock=utc_clock)
