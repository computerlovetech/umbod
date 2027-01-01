import os
from typing import Annotated, Self, Union

from pydantic import ConfigDict, Field, ModelWrapValidatorHandler, field_validator, model_validator

from umbod.config.connector_reads import ConnectorReadOperations
from umbod.config.base import ConfigModel, validate_without_error_inputs
from umbod.core.usage.config import PersonalUsageConfig
from umbod.core.cleanup.config import CleanupConfig
from umbod.core.connectors.downstream_mcp.config import ConnectorSecurityConfig
from umbod.core.connectors.downstream_mcp.personal.config import PersonalConnectionsConfig
from umbod.hosting.config import (
    EndpointsConfig,
    RuntimeConfig,
    validate_collector_base_url as validate_collector_base_url,
    validate_site_origin as validate_site_origin,
)
from umbod.infrastructure import (
    FilesystemContentConfig as FilesystemContentConfig,
    InMemoryFilesystemContentConfig as InMemoryFilesystemContentConfig,
    LocalFilesystemContentConfig as LocalFilesystemContentConfig,
    S3FilesystemContentConfig as S3FilesystemContentConfig,
    OtlpReceiverConfig,
    InMemoryConnectorStoreConfig,
    PostgreSQLConnectorStoreConfig,
    ConnectorStoreConfig,
    SQLiteConnectorStoreConfig,
    TelemetryAnalyticsConfig,
    validate_telemetry_analytics_sqlite_path as validate_telemetry_analytics_sqlite_path,
)
from umbod.config.mcp_administrator import McpAdministratorConfig
from umbod.mcp.auth_settings import OAuthStorageConfig, OidcConfig
from umbod.mcp.config import McpConfig
from umbod.mcp.filesystem_settings import FilesystemRuntimeConfig
from umbod.rest.config import AdminAuthConfig, CorsConfig, RestConfig, UserProfileConfig


PersistenceConfig = Annotated[
    Union[InMemoryConnectorStoreConfig, SQLiteConnectorStoreConfig, PostgreSQLConnectorStoreConfig],
    Field(discriminator="type"),
]


class FeatureTogglesConfig(ConfigModel):
    mcp_administrator_enabled: bool = True


class PermissionsConfig(ConfigModel):
    user_grants_enabled: bool = True


class AppConfig(ConfigModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    connector_read_operations: ConnectorReadOperations = Field(default_factory=frozenset, exclude=True, repr=False)
    installed_connectors: str | None = Field(
        default_factory=lambda: os.environ.get("UMBOD_INSTALLED_CONNECTORS"), exclude=True, repr=False,
    )
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    endpoints: EndpointsConfig = Field(default_factory=EndpointsConfig)
    rest: RestConfig = Field(default_factory=RestConfig)
    otlp_receiver: OtlpReceiverConfig = Field(default_factory=OtlpReceiverConfig)
    cleanup: CleanupConfig = Field(default_factory=CleanupConfig)
    personal_usage: PersonalUsageConfig = Field(default_factory=PersonalUsageConfig)
    telemetry_analytics: TelemetryAnalyticsConfig = Field(
        default_factory=TelemetryAnalyticsConfig
    )
    mcp: McpConfig = Field(default_factory=McpConfig)
    mcp_administrator: McpAdministratorConfig = Field(
        default_factory=McpAdministratorConfig
    )
    oidc: OidcConfig = Field(default_factory=OidcConfig)
    oauth_storage: OAuthStorageConfig = Field(default_factory=OAuthStorageConfig)
    connector_security: ConnectorSecurityConfig = Field(
        default_factory=ConnectorSecurityConfig
    )
    connector_store: PersistenceConfig = Field(
        default_factory=InMemoryConnectorStoreConfig
    )
    filesystem: FilesystemRuntimeConfig = Field(default_factory=FilesystemRuntimeConfig)
    cors: CorsConfig = Field(default_factory=CorsConfig)
    feature_toggles: FeatureTogglesConfig = Field(default_factory=FeatureTogglesConfig)
    permissions: PermissionsConfig = Field(default_factory=PermissionsConfig)
    admin_authentication: AdminAuthConfig = Field(default_factory=AdminAuthConfig)
    user_profile: UserProfileConfig = Field(default_factory=UserProfileConfig)
    personal_connections: PersonalConnectionsConfig = Field(
        default_factory=PersonalConnectionsConfig
    )

    @model_validator(mode="after")
    def validate_deployment_storage(self) -> Self:
        if self.runtime.deployment_mode != "cluster":
            return self
        if self.connector_store.type != "postgresql":
            raise ValueError("UMBOD_DEPLOYMENT_MODE=cluster requires UMBOD_CONNECTOR_STORE=postgresql")
        if self.filesystem.content.type != "s3":
            raise ValueError("UMBOD_DEPLOYMENT_MODE=cluster requires UMBOD_FILESYSTEM_CONTENT_BACKEND=s3")
        return self

    @model_validator(mode="after")
    def validate_mcp_administrator_hosting(self) -> "AppConfig":
        administrator = self.mcp_administrator
        if (
            not self.feature_toggles.mcp_administrator_enabled
            or administrator.hosting != "separate"
        ):
            return self
        administrator.validate_dedicated_settings()
        reserved_ports = {
            self.rest.port,
            self.rest.metrics_port,
            self.mcp.port,
            self.mcp.metrics_port,
        }
        if self.otlp_receiver.enabled:
            reserved_ports.add(self.otlp_receiver.port)
        administrator.validate_reserved_ports(reserved_ports)
        return self

    @model_validator(mode="after")
    def validate_telemetry_analytics_storage(self) -> "AppConfig":
        if self.telemetry_analytics.enabled and self.connector_store.type == "sqlite":
            self.telemetry_analytics.validate_application_file_separation(self.connector_store.sqlite_path)
        return self

    @model_validator(mode="after")
    def validate_personal_connections(self) -> "AppConfig":
        self.personal_connections.validate_runtime_requirements(
            persistence=self.connector_store,
            security=self.connector_security,
            runtime=self.runtime,
            authentication=self.admin_authentication,
            mcp=self.mcp,
            oidc=self.oidc,
        )
        return self

    @model_validator(mode="after")
    def validate_user_profile(self) -> "AppConfig":
        self.user_profile.validate_authentication(self.runtime, self.admin_authentication, self.oidc)
        return self

    @model_validator(mode="after")
    def validate_rest_authentication(self) -> "AppConfig":
        self.admin_authentication.validate_runtime_authentication(self.runtime)
        return self

    @field_validator("connector_store", mode="before")
    @classmethod
    def normalize_connector_store_config(cls, value: object) -> object:
        if type(value) is ConnectorStoreConfig:
            return value.model_dump()
        return value

    @model_validator(mode="wrap")
    @classmethod
    def redact_validation_inputs(cls, value: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        return validate_without_error_inputs(value, handler)
