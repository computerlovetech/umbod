import re
from typing import Literal

from pydantic import Field, field_validator

from umbod.config import defaults
from umbod.config.base import ConfigModel
from umbod.hosting.config import OIDC_AUTH_RECIPES, RuntimeConfig
from umbod.mcp.auth_settings import OidcConfig


class RestConfig(ConfigModel):
    metrics_enabled: bool = True
    port: int = Field(default=defaults.REST_PORT, gt=0)
    metrics_port: int = Field(default=defaults.REST_METRICS_PORT, gt=0)


class CorsConfig(ConfigModel):
    origins: list[str] = Field(default_factory=lambda: [defaults.PUBLIC_SITE_ORIGIN])


class AdminAuthConfig(ConfigModel):
    environment: Literal["local", "production"] = "local"
    mode: Literal["disabled", "jwt", "simulation"] = "simulation"
    jwt_header_name: str = defaults.ADMIN_JWT_HEADER_NAME
    jwks_url: str = ""
    membership_claim: str = defaults.PERMISSION_GROUP_CLAIM
    required_membership: str = defaults.ADMIN_REQUIRED_MEMBERSHIP
    simulated_admin: bool = True
    simulated_user_id: str = defaults.ADMIN_SIMULATED_USER_ID
    simulated_user_email: str = defaults.ADMIN_SIMULATED_USER_EMAIL
    simulated_user_name: str = defaults.ADMIN_SIMULATED_USER_NAME
    debug_enabled: bool = False

    def validate_runtime_authentication(self, runtime: RuntimeConfig) -> None:
        if runtime.profile == "production" and (
            runtime.auth not in OIDC_AUTH_RECIPES
            or self.mode != "jwt"
            or self.environment != "production"
        ):
            raise ValueError("Production REST requires real sign-in and production JWT authentication")
        if self.environment == "production" and self.mode != "jwt":
            raise ValueError("Production REST requires production JWT authentication")


class UserProfileConfig(ConfigModel):
    mode: Literal["access_claims", "id_token"] = "access_claims"
    jwt_header_name: str = "X-Auth-Request-ID-Token"
    name_claim: str = "name"
    email_claim: str = "email"
    picture_claim: str = "picture"

    @field_validator("jwt_header_name")
    @classmethod
    def validate_header(cls, value: str) -> str:
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", value):
            raise ValueError("User profile JWT header must be an HTTP header name")
        if value.lower() == "authorization":
            raise ValueError("User profile JWT header cannot be Authorization")
        return value

    @field_validator("name_claim", "email_claim", "picture_claim")
    @classmethod
    def validate_mapping(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("User profile claim mappings must not be blank")
        return value

    def validate_authentication(self, authentication: AdminAuthConfig, oidc: OidcConfig) -> None:
        if self.jwt_header_name.lower() == authentication.jwt_header_name.lower():
            raise ValueError("User profile and access JWT headers must be distinct")
        if self.mode == "id_token":
            if authentication.mode != "jwt" or authentication.environment != "production":
                raise ValueError("ID-token profiles require real production JWT authentication")
            if not all(value.strip() for value in (oidc.issuer_url, oidc.client_id, authentication.jwks_url)):
                raise ValueError("ID-token profiles require OIDC issuer, client ID and admin JWKS URL")
