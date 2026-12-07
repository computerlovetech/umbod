from typing import TYPE_CHECKING, Protocol

from umbod.config.base import ConfigModel

if TYPE_CHECKING:
    from umbod.core.connectors.downstream_mcp.config import ConnectorSecurityConfig
    from umbod.hosting.config import RuntimeConfig
    from umbod.mcp.auth_settings import OidcConfig
    from umbod.mcp.config import McpConfig
    from umbod.rest.config import AdminAuthConfig


class PersistenceDurability(Protocol):
    @property
    def is_durable(self) -> bool: ...


class PersonalConnectionsConfig(ConfigModel):
    enabled: bool = False
    identity_namespace: str = ""
    oauth_enabled: bool = False

    def validate_runtime_requirements(
        self, *, persistence: PersistenceDurability, security: "ConnectorSecurityConfig",
        runtime: "RuntimeConfig", authentication: "AdminAuthConfig",
        mcp: "McpConfig", oidc: "OidcConfig",
    ) -> None:
        self._validate_oauth_requirements(persistence, security)
        if not self.enabled:
            return
        namespace = self.identity_namespace
        if not namespace.strip() or namespace != namespace.strip():
            raise ValueError(
                "Personal connections require a nonblank identity namespace"
            )
        if authentication.mode == "disabled" or mcp.auth_mode == "none":
            raise ValueError("Personal connections require REST and MCP authentication")
        production = (
            runtime.profile == "production"
            or authentication.environment == "production"
        )
        insecure = (
            runtime.auth == "dev"
            or authentication.environment == "development"
            or authentication.mode == "simulation"
            or mcp.auth_mode == "single_test_user"
        )
        if production and insecure:
            raise ValueError(
                "Production personal connections require real JWT and MCP OIDC authentication"
            )
        if insecure:
            if (
                not namespace.startswith("test:")
                or not namespace.removeprefix("test:").strip()
            ):
                raise ValueError(
                    "Development personal connections require a test: identity namespace"
                )
            return
        if authentication.mode != "jwt" or mcp.auth_mode != "oidc":
            raise ValueError(
                "Personal connections require JWT and MCP OIDC authentication"
            )
        if not all(
            value.strip()
            for value in (
                oidc.issuer_url,
                oidc.audience,
                authentication.jwks_url,
            )
        ):
            raise ValueError(
                "Personal connections require OIDC issuer, audience and JWKS"
            )
        if oidc.provider == "azure_entra_id" and not oidc.tenant_id.strip():
            raise ValueError("Personal connections require an Entra tenant")

    def _validate_oauth_requirements(
        self, persistence: PersistenceDurability, security: "ConnectorSecurityConfig",
    ) -> None:
        if not self.oauth_enabled:
            return
        if not self.enabled:
            raise ValueError("Personal OAuth requires personal connections to be enabled")
        if not persistence.is_durable:
            raise ValueError("Personal OAuth requires persistent storage")
        if not security.configuration_secret.strip():
            raise ValueError("Personal OAuth requires a configured encryption secret")
