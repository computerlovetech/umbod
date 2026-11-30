from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_client import (
    oauth_client,
)
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_session import (
    FastMCPOAuthSessionFactory,
)
from umbod.core.connectors.downstream_mcp.oauth.ports import OAuthHost
from umbod.core.connectors.downstream_mcp.oauth.service import OAuthService

from ..http import (
    OutboundHttpBackend,
    OutboundHttpClientFactory,
    OutboundHttpClientOptions,
)
from .discovery import HttpOAuthDiscovery


def create_oauth_service(host: OAuthHost) -> OAuthService:
    metadata_clients = OutboundHttpClientFactory(
        connect_timeout_seconds=8,
        read_timeout_seconds=8,
        write_timeout_seconds=8,
        pool_timeout_seconds=8,
        options=OutboundHttpClientOptions(
            use_environment_settings=True,
            follow_redirects=False,
            max_connections=100,
            max_idle_connections=20,
            idle_connection_timeout_seconds=5.0,
        ),
        backend=OutboundHttpBackend.HTTPX2,
    )
    return OAuthService(
        host,
        FastMCPOAuthSessionFactory(oauth_client),
        HttpOAuthDiscovery(metadata_clients.create),
    )
