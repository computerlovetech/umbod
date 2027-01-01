from typing import Literal

from umbod.config.app import (
    AdminAuthConfig,
    AppConfig,
    McpConfig,
    OidcConfig,
    PersonalConnectionsConfig,
    RuntimeConfig,
)

Provider = Literal["google", "auth0", "azure_entra_id"]


def personal_settings(
    provider: Provider = "google", namespace: str = "authority", tenant: str = "tenant"
) -> AppConfig:
    return AppConfig(
        runtime=RuntimeConfig(profile="production", auth="entra" if provider == "azure_entra_id" else provider),
        admin_authentication=AdminAuthConfig(
            environment="production", mode="jwt", jwks_url="https://upstream/keys"
        ),
        mcp=McpConfig(auth_mode="oidc"),
        oidc=OidcConfig(
            provider=provider,
            issuer_url="https://upstream/",
            audience="api",
            tenant_id=tenant,
        ),
        personal_connections=PersonalConnectionsConfig(
            enabled=True, identity_namespace=namespace
        ),
    )
