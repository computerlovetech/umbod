from functools import partial
from pathlib import Path

from fastmcp.server.auth.auth import TokenVerifier as FastMCPTokenVerifier
from fastmcp.server.auth.providers.auth0 import Auth0Provider
from fastmcp.server.auth.providers.azure import AzureProvider
from fastmcp.server.auth.providers.google import GoogleProvider
from key_value.aio.protocols import AsyncKeyValue

from umbod.config.identity_policy import local_development_identity_enabled
from umbod.core.connectors.downstream_mcp.personal.connections.development_identity_models import SimulatedUserIdentity
from umbod.mcp.auth.client_storage import MCPOAuthClientStorageFactory
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider, local_mcp_claims
from umbod.mcp.auth.group_scope import ScopeMembershipSource
from umbod.mcp.auth.scoped_oauth import (
    ReadConsentGroupLabels,
    ScopedAuth0Provider,
    ScopedAzureProvider,
    ScopedGoogleProvider,
    ScopedOAuthProxy,
)
from umbod.mcp.settings import MCPAppSettings

MCPAuthProvider = (
    FastMCPTokenVerifier
    | Auth0Provider
    | AzureProvider
    | GoogleProvider
    | SingleTestUserOAuthProvider
)


class MCPAuthProviderFactory:
    def create(self, settings: MCPAppSettings) -> MCPAuthProvider | None:
        base_url = settings.endpoints.mcp_base_url
        if settings.mcp.auth_mode == "single_test_user":
            return self._create_local_provider(settings, base_url, settings.mcp.permission_group_claim)
        return self.create_for_base_url(settings, base_url)

    def create_for_base_url(self, settings: MCPAppSettings, base_url: str) -> MCPAuthProvider | None:
        auth_mode = settings.mcp.auth_mode
        if auth_mode == "none":
            return None
        if auth_mode == "single_test_user":
            return self._create_local_provider(settings, base_url, "")
        if auth_mode == "oidc":
            return self._create_oidc_provider(settings, base_url, scoped=False)
        raise ValueError(f"Unsupported UMBOD_MCP_AUTH_MODE: {auth_mode}")

    def _create_local_provider(
        self, settings: MCPAppSettings, base_url: str, permission_claim: str,
    ) -> SingleTestUserOAuthProvider:
        if not local_development_identity_enabled(settings):
            raise ValueError("MCP test authentication requires UMBOD_PROFILE=local and UMBOD_AUTH=dev")
        authentication = settings.admin_authentication
        identity = SimulatedUserIdentity(
            user_id=authentication.simulated_user_id,
            email=authentication.simulated_user_email,
            name=authentication.simulated_user_name,
            membership_claim=authentication.membership_claim,
            required_membership=authentication.required_membership,
            simulated_admin=authentication.simulated_admin,
        )
        return SingleTestUserOAuthProvider(
            bearer_token=settings.mcp.test_bearer_token,
            base_url=base_url,
            verified_claims=partial(local_mcp_claims, identity, permission_claim),
        )

    def create_scoped_public_oidc(
        self,
        settings: MCPAppSettings,
        memberships: ScopeMembershipSource,
        read_group_labels: ReadConsentGroupLabels,
    ) -> ScopedOAuthProxy:
        provider = self._create_oidc_provider(settings, settings.endpoints.mcp_base_url, scoped=True)
        if not isinstance(provider, ScopedOAuthProxy):
            raise TypeError("Public MCP OIDC requires a scoped provider")
        provider.scope_memberships = memberships
        provider.read_consent_group_labels = read_group_labels
        return provider

    def _create_oidc_provider(self, settings: MCPAppSettings, base_url: str, *, scoped: bool) -> MCPAuthProvider:
        provider = settings.oidc.provider
        storage_settings = settings.oauth_storage
        if scoped:
            storage_settings = storage_settings.model_copy(update={
                "directory": str(Path(storage_settings.directory) / "public-group-scoped"),
            })
        client_storage = MCPOAuthClientStorageFactory().create(storage_settings)
        if provider == "google":
            return self._create_google_provider(settings, client_storage, base_url, ScopedGoogleProvider if scoped else GoogleProvider)
        if provider == "azure_entra_id":
            return self._create_azure_provider(settings, client_storage, base_url, ScopedAzureProvider if scoped else AzureProvider)
        if provider == "auth0":
            return self._create_auth0_provider(settings, client_storage, base_url, ScopedAuth0Provider if scoped else Auth0Provider)
        raise ValueError(f"Unsupported UMBOD_OIDC_PROVIDER: {provider}")

    def _create_google_provider(
        self, settings: MCPAppSettings, client_storage: AsyncKeyValue, base_url: str, provider_type: type[GoogleProvider],
    ) -> GoogleProvider:
        return provider_type(
            client_id=settings.oidc.client_id,
            client_secret=settings.oidc.client_secret or None,
            base_url=base_url,
            required_scopes=settings.oidc.required_scopes,
            client_storage=client_storage,
            jwt_signing_key=settings.oidc.jwt_signing_key or None,
        )

    def _create_azure_provider(
        self, settings: MCPAppSettings, client_storage: AsyncKeyValue, base_url: str, provider_type: type[AzureProvider],
    ) -> AzureProvider:
        return provider_type(
            client_id=settings.oidc.client_id,
            client_secret=settings.oidc.client_secret or None,
            tenant_id=settings.oidc.tenant_id,
            required_scopes=settings.oidc.required_scopes,
            base_url=base_url,
            client_storage=client_storage,
            jwt_signing_key=settings.oidc.jwt_signing_key or None,
        )

    def _create_auth0_provider(
        self, settings: MCPAppSettings, client_storage: AsyncKeyValue, base_url: str, provider_type: type[Auth0Provider],
    ) -> Auth0Provider:
        return provider_type(
            config_url=settings.oidc.config_url,
            client_id=settings.oidc.client_id,
            client_secret=settings.oidc.client_secret,
            audience=settings.oidc.audience,
            base_url=base_url,
            required_scopes=settings.oidc.required_scopes,
            client_storage=client_storage,
            jwt_signing_key=settings.oidc.jwt_signing_key or None,
        )
