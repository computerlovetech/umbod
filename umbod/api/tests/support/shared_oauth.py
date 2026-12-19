import time

from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken

from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage import AuthorizationDocument


def shared_oauth_document(endpoint: str = "https://tools.example/mcp", expired: bool = False) -> AuthorizationDocument:
    return AuthorizationDocument(
        endpoint_url=endpoint,
        client_info=OAuthClientInformationFull(
            client_id="client",
            redirect_uris=["http://127.0.0.1/callback"],
            token_endpoint_auth_method="none",
        ),
        tokens=OAuthToken(
            access_token="old-access",
            refresh_token="old-refresh",
            token_type="Bearer",
            expires_in=3600,
        ),
        expires_at=time.time() + (-10 if expired else 3600),
        metadata=OAuthMetadata(
            issuer="https://auth.example",
            authorization_endpoint="https://auth.example/authorize",
            token_endpoint="https://auth.example/token",
            response_types_supported=["code"],
        ),
        authorization_server="https://auth.example",
    )
