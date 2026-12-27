from dataclasses import dataclass

from umbod.config.defaults import LOCAL_DOWNSTREAM_MCP_CREDENTIAL_SECRET
from umbod.core.configuration.persistence import AuthenticatedTextCipher, TextCipher
from umbod.core.connectors.downstream_mcp.config import ConnectorSecurityConfig


@dataclass(frozen=True)
class ConnectorCiphers:
    sdk_http: TextCipher
    downstream_mcp: TextCipher
    bearer_encryption_available: bool
    oauth_application_encryption_available: bool

    @classmethod
    def from_settings(cls, settings: ConnectorSecurityConfig) -> "ConnectorCiphers":
        secret = settings.configuration_secret
        configured = AuthenticatedTextCipher(secret)
        available = bool(secret.strip())
        if secret:
            return cls(configured, configured, available, available)
        return cls(
            sdk_http=configured,
            downstream_mcp=AuthenticatedTextCipher(LOCAL_DOWNSTREAM_MCP_CREDENTIAL_SECRET),
            bearer_encryption_available=False,
            oauth_application_encryption_available=True,
        )
