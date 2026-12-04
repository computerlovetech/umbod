from typing import Literal

from pydantic import Field

from umbod.config import defaults
from umbod.config.base import ConfigModel


class OidcConfig(ConfigModel):
    provider: Literal["google", "azure_entra_id", "auth0"] = "google"
    config_url: str = ""
    issuer_url: str = ""
    client_id: str = ""
    client_secret: str = ""
    audience: str = ""
    tenant_id: str = ""
    required_scopes: list[str] = Field(default_factory=list)
    jwt_signing_key: str = ""


class OAuthStorageConfig(ConfigModel):
    directory: str = defaults.OAUTH_STORAGE_DIRECTORY
    encryption_key: str = ""
