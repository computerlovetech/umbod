from umbod.core.connectors.downstream_mcp.oauth.provider import InteractiveConnectorOAuth
import ssl
from typing import Protocol, TypeAlias

from pydantic import SecretStr

from .client import FastMcpClient, create_shared_mcp_client

from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth import (
    SignInRequired,
)
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage import (
    AuthorizationDocument,
    ConnectorOAuthStorage,
)
from umbod.core.connectors.downstream_mcp.adapters.fastmcp.oauth_storage_adapters import (
    DetachedConnectorOAuthStorage,
    PersistedConnectorOAuthStorage,
)
from umbod.core.connectors.downstream_mcp.connection import (
    DownstreamMcpConnectionConfiguration,
    OAuthConnectionConfiguration,
    StaticBearerConnectionConfiguration,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DownstreamConnectorValidationError,
    DownstreamConnectorValidationFailed,
)
from umbod.core.connectors.downstream_mcp.stores.ports import EncryptedCredentialStore

TlsVerification: TypeAlias = ssl.SSLContext | bool | str


class FastMCPConnectionStrategy(Protocol):
    @property
    def configuration(self) -> DownstreamMcpConnectionConfiguration: ...

    def create_client(self, *, probe: bool) -> FastMcpClient: ...

    def export_authorization(self) -> SecretStr | None: ...


class FastMCPConnectionFactory(Protocol):
    def create(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> FastMCPConnectionStrategy: ...


class _FastMCPConnection:
    def __init__(
        self,
        configuration: DownstreamMcpConnectionConfiguration,
        tls_verification: TlsVerification,
    ) -> None:
        self._configuration = configuration
        self._tls_verification = tls_verification

    @property
    def configuration(self) -> DownstreamMcpConnectionConfiguration:
        return self._configuration

    def export_authorization(self) -> SecretStr | None:
        return None


class FastMCPUnauthenticatedConnection(_FastMCPConnection):
    def create_client(self, *, probe: bool) -> FastMcpClient:
        return create_shared_mcp_client(
            self.configuration.endpoint_url, self._tls_verification, probe=probe, headers={},
        )


class FastMCPStaticBearerConnection(_FastMCPConnection):
    def __init__(
        self,
        configuration: StaticBearerConnectionConfiguration,
        tls_verification: TlsVerification,
    ) -> None:
        super().__init__(configuration, tls_verification)
        self._bearer_configuration = configuration

    def create_client(self, *, probe: bool) -> FastMcpClient:
        configuration = self._bearer_configuration
        token = configuration.bearer_token.get_secret_value()
        if configuration.header_type == "bearer":
            headers = {"Authorization": f"Bearer {token}"}
        elif configuration.header_type == "basic":
            headers = {"Authorization": f"Basic {token}"}
        else:
            if configuration.custom_header_name is None:
                raise ValueError("custom header name is required")
            headers = {configuration.custom_header_name: token}
        return create_shared_mcp_client(
            configuration.endpoint_url, self._tls_verification, probe=probe, headers=headers,
        )


class FastMCPOAuthConnection(_FastMCPConnection):
    def __init__(
        self,
        configuration: OAuthConnectionConfiguration,
        tls_verification: TlsVerification,
        storage: ConnectorOAuthStorage,
    ) -> None:
        super().__init__(configuration, tls_verification)
        if (
            storage.document.endpoint_url != configuration.endpoint_url
            or storage.connector_id != configuration.connector_id
        ):
            raise SignInRequired()
        self._oauth = InteractiveConnectorOAuth(storage)

    def create_client(self, *, probe: bool) -> FastMcpClient:
        return create_shared_mcp_client(
            self.configuration.endpoint_url, self._tls_verification, probe=probe, auth=self._oauth,
        )

    def export_authorization(self) -> SecretStr | None:
        return self._oauth.storage.export()


class FastMCPDownstreamConnectionFactory:
    def __init__(
        self,
        tls_verification: TlsVerification,
        credentials: EncryptedCredentialStore,
        *,
        oauth_enabled: bool,
    ) -> None:
        self._tls_verification = tls_verification
        self._credentials = credentials
        self._oauth_enabled = oauth_enabled

    def create(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> FastMCPConnectionStrategy:
        if configuration.connection_type == "none":
            return FastMCPUnauthenticatedConnection(
                configuration, self._tls_verification
            )
        if configuration.connection_type == "static_bearer":
            return FastMCPStaticBearerConnection(
                configuration, self._tls_verification
            )
        if not self._oauth_enabled:
            raise DownstreamConnectorValidationError(
                DownstreamConnectorValidationFailed(code="oauth_disabled")
            )
        document = AuthorizationDocument.model_validate_json(
            configuration.authorization.get_secret_value()
        )
        storage: ConnectorOAuthStorage
        if configuration.persist_refresh:
            storage = PersistedConnectorOAuthStorage(
                document, configuration.connector_id, self._credentials
            )
        else:
            storage = DetachedConnectorOAuthStorage(document, configuration.connector_id)
        return FastMCPOAuthConnection(
            configuration, self._tls_verification, storage
        )
