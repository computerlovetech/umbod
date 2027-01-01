from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from umbod.config.operator import OperatorSettings


class ServerRootSettings(BaseSettings):
    model_config = OperatorSettings.model_config

    root_secret: str = Field(validation_alias="UMBOD_ROOT_SECRET", repr=False)


class ApiFrontendSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    enabled: bool = Field(default=False, validation_alias="UMBOD_API_WITH_FRONTEND")
    auth0_domain: str = Field(default="", validation_alias="PUBLIC_AUTH0_DOMAIN")
    client_id: str = Field(default="", validation_alias="PUBLIC_AUTH0_CLIENT_ID")
    return_to: str = Field(default="", validation_alias="PUBLIC_LOGOUT_RETURN_URL")


class ApiFrontendStartupError(ValueError):
    pass
