from typing import Protocol

from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken
from pydantic import Field, SecretStr

from umbod.proxies import Model


class AuthorizationDocument(Model):
    endpoint_url: str
    client_info: OAuthClientInformationFull | None = Field(default=None, repr=False)
    tokens: OAuthToken | None = Field(default=None, repr=False)
    expires_at: float | None = None
    metadata: OAuthMetadata | None = None
    authorization_server: str | None = None

    @property
    def has_authorization(self) -> bool:
        return self.tokens is not None

    @classmethod
    def for_endpoint(cls, authorization: SecretStr, endpoint_url: str) -> "AuthorizationDocument | None":
        document = cls.model_validate_json(authorization.get_secret_value())
        return document if document.endpoint_url == endpoint_url else None


class ConnectorOAuthStorage(Protocol):
    document: AuthorizationDocument
    connector_id: str

    async def load(self) -> None: ...
    async def save(self) -> None: ...
    def export(self) -> SecretStr: ...
    async def get_tokens(self) -> OAuthToken | None: ...
    async def set_tokens(self, tokens: OAuthToken) -> None: ...
    async def get_client_info(self) -> OAuthClientInformationFull | None: ...
    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None: ...
