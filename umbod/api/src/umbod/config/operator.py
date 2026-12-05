from typing import Annotated, Literal, Optional, Self

from pydantic import (
    Field,
    FiniteFloat,
    ModelWrapValidatorHandler,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from umbod.config import defaults
from umbod.config.base import validate_without_error_inputs
from umbod.core.usage.config import PersonalUsageConfig
from umbod.hosting.config import validate_collector_base_url
from umbod.infrastructure import PostgreSQLOperatorFields, validate_telemetry_analytics_sqlite_path

Profile = str
AuthRecipe = str
PersonalConnectionsMode = bool | Literal["auto"]

_FILESYSTEM_CONTENT_FIELDS = frozenset({
    "filesystem_content_directory",
    "filesystem_content_backend",
    "filesystem_s3_bucket",
    "filesystem_s3_region",
    "filesystem_s3_endpoint_url",
    "filesystem_s3_prefix",
    "filesystem_s3_addressing_style",
})
_BOOLEAN = TypeAdapter(bool)


def _filesystem_disabled(value: object) -> bool:
    try:
        return _BOOLEAN.validate_python(value) is False
    except ValidationError:
        return False


def _parse_comma_separated_values(value: str | list[str]) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class OperatorSettings(BaseSettings, PostgreSQLOperatorFields):
    model_config = SettingsConfigDict(
        env_prefix="UMBOD_",
        env_file=".env",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    profile: str = "local"
    auth: Optional[str] = None

    app_name: str = defaults.APP_NAME
    log_level: str = defaults.LOG_LEVEL
    access_log_enabled: bool = defaults.ACCESS_LOG_ENABLED
    personal_connections_enabled: PersonalConnectionsMode = "auto"
    personal_connections_oauth_enabled: PersonalConnectionsMode = "auto"
    personal_connections_identity_namespace: str = ""
    cleanup_job_timeout_seconds: FiniteFloat = Field(default=5.0, gt=0, le=3600)
    personal_usage_enabled: bool = True
    personal_usage_queue_capacity: int = Field(default=4096, ge=1, le=65536)
    personal_usage_max_record_bytes: int = Field(default=2048, ge=256, le=65536)
    personal_usage_batch_size: int = Field(default=128, ge=1, le=1024)
    personal_usage_flush_interval_seconds: FiniteFloat = Field(default=1.0, gt=0, le=60)
    personal_usage_write_timeout_seconds: FiniteFloat = Field(default=5.0, gt=0, le=60)
    personal_usage_max_retries: int = Field(default=3, ge=0, le=5)
    personal_usage_shutdown_timeout_seconds: FiniteFloat = Field(default=10.0, gt=0, le=120)
    personal_usage_retention_days: int = Field(default=90, ge=1, le=3650)

    @model_validator(mode="after")
    def validate_personal_usage(self) -> "OperatorSettings":
        PersonalUsageConfig(
            enabled=self.personal_usage_enabled,
            queue_capacity=self.personal_usage_queue_capacity,
            max_record_bytes=self.personal_usage_max_record_bytes,
            batch_size=self.personal_usage_batch_size,
            flush_interval_seconds=self.personal_usage_flush_interval_seconds,
            write_timeout_seconds=self.personal_usage_write_timeout_seconds,
            max_retries=self.personal_usage_max_retries,
            shutdown_timeout_seconds=self.personal_usage_shutdown_timeout_seconds,
            retention_days=self.personal_usage_retention_days,
        )
        return self

    telemetry_analytics_enabled: bool = False
    telemetry_analytics_sqlite_path: str = defaults.TELEMETRY_ANALYTICS_SQLITE_PATH
    telemetry_analytics_raw_archive_enabled: bool = False
    telemetry_analytics_raw_archive_retention_days: int = Field(
        default=defaults.TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS, gt=0,
    )
    otlp_public_base_url: str = ""

    @field_validator("otlp_public_base_url")
    @classmethod
    def validate_public_collector_url(cls, value: str) -> str:
        return validate_collector_base_url(value)

    otlp_host: str = "0.0.0.0"
    otlp_port: int = Field(default=4318, gt=0, le=65535)
    otlp_enabled: bool = False
    otlp_bearer_token: str = Field(default="", repr=False)
    otlp_allow_unauthenticated: bool = False
    otlp_max_request_bytes: int = Field(default=defaults.OTLP_MAX_REQUEST_BYTES, gt=0)

    public_site_origin: str = Field(
        default=defaults.PUBLIC_SITE_ORIGIN,
        validation_alias="UMBOD_PUBLIC_SITE_ORIGIN",
    )
    public_api_origin: str = Field(
        default=defaults.PUBLIC_API_ORIGIN,
        validation_alias="UMBOD_PUBLIC_API_ORIGIN",
    )
    public_mcp_origin: str = Field(
        default=defaults.PUBLIC_MCP_ORIGIN,
        validation_alias="UMBOD_PUBLIC_MCP_ORIGIN",
    )
    internal_api_origin: str = Field(
        default=defaults.INTERNAL_API_ORIGIN,
        validation_alias="UMBOD_INTERNAL_API_ORIGIN",
    )

    filesystem_enabled: bool = True
    require_mcp_file_deletion_approval: bool | None = None
    filesystem_upload_max_bytes: int = Field(
        default=defaults.FILESYSTEM_UPLOAD_MAX_BYTES, gt=0
    )
    filesystem_preview_max_bytes: int = Field(
        default=defaults.FILESYSTEM_PREVIEW_MAX_BYTES, gt=0, le=9_007_199_254_740_991
    )

    @field_validator("filesystem_preview_max_bytes", mode="before")
    @classmethod
    def validate_filesystem_preview_max_bytes(cls, value: object) -> int:
        if isinstance(value, str) and value.isascii() and value.isdecimal() and not value.startswith("0"):
            return int(value)
        if type(value) is int:
            return value
        raise ValueError("Filesystem preview limit must be an integer number of bytes")

    filesystem_content_directory: Optional[str] = None
    filesystem_content_backend: Literal["local", "s3"] = "local"
    filesystem_s3_bucket: str = ""
    filesystem_s3_region: str = "us-east-1"
    filesystem_s3_endpoint_url: str = ""
    filesystem_s3_prefix: str = ""
    filesystem_s3_addressing_style: Literal["auto", "virtual", "path"] = "auto"

    @model_validator(mode="before")
    @classmethod
    def ignore_content_settings_without_filesystem(cls, data: object) -> object:
        if isinstance(data, dict) and _filesystem_disabled(data.get("filesystem_enabled", True)):
            return {
                name: value for name, value in data.items()
                if name not in _FILESYSTEM_CONTENT_FIELDS
            }
        return data

    @model_validator(mode="after")
    def validate_filesystem_backend_settings(self) -> "OperatorSettings":
        if self.filesystem_content_backend == "local" and (
            self.filesystem_s3_bucket
            or self.filesystem_s3_endpoint_url
            or self.filesystem_s3_prefix
            or self.filesystem_s3_region != "us-east-1"
            or self.filesystem_s3_addressing_style != "auto"
        ):
            raise ValueError("S3 settings require the S3 content backend")
        return self

    data_dir: str = defaults.DATA_DIR
    connector_store: Literal["inmemory", "sqlite", "postgresql"] = Field(
        default="inmemory",
        validation_alias="UMBOD_CONNECTOR_STORE",
    )
    connector_store_sqlite_path: Optional[str] = Field(
        default=None,
        validation_alias="UMBOD_CONNECTOR_STORE_SQLITE_PATH",
    )
    root_secret: str = Field(
        default="",
        validation_alias="UMBOD_ROOT_SECRET",
    )
    openapi_json_import_max_bytes: int = Field(
        default=defaults.OPENAPI_JSON_IMPORT_MAX_BYTES,
        gt=0,
    )
    openapi_url_retrieval_timeout_seconds: float = Field(
        default=defaults.OPENAPI_URL_RETRIEVAL_TIMEOUT_SECONDS, gt=0
    )
    openapi_execution_connect_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_CONNECT_TIMEOUT_SECONDS, gt=0
    )
    openapi_execution_read_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_READ_TIMEOUT_SECONDS, gt=0
    )
    openapi_execution_write_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_WRITE_TIMEOUT_SECONDS, gt=0
    )
    openapi_execution_pool_timeout_seconds: float = Field(
        default=defaults.OPENAPI_EXECUTION_POOL_TIMEOUT_SECONDS, gt=0
    )
    cors_origins: Annotated[Optional[list[str]], NoDecode] = Field(
        default=None,
        validation_alias="UMBOD_CORS_ORIGINS",
    )

    oidc_domain: str = ""
    oidc_tenant_id: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_audience: str = ""
    oidc_config_url: str = ""
    oidc_issuer_url: str = ""
    oidc_required_scopes: Annotated[list[str], NoDecode] = Field(default_factory=list)
    oauth_storage_directory: Optional[str] = Field(
        default=None,
        validation_alias="UMBOD_OAUTH_STORAGE_DIRECTORY",
    )
    admin_group: str = Field(
        default=defaults.ADMIN_REQUIRED_MEMBERSHIP,
        validation_alias="UMBOD_ADMIN_GROUP",
    )
    admin_membership_claim: Optional[str] = Field(
        default=None,
        validation_alias="UMBOD_ADMIN_MEMBERSHIP_CLAIM",
    )
    mcp_permission_claim: Optional[str] = Field(
        default=None,
        validation_alias="UMBOD_MCP_PERMISSION_CLAIM",
    )
    admin_jwks_url: str = Field(
        default="",
        validation_alias="UMBOD_ADMIN_JWKS_URL",
    )

    rest_port: int = Field(
        default=defaults.REST_PORT,
        gt=0,
        validation_alias="UMBOD_REST_PORT",
    )
    rest_metrics_port: int = Field(
        default=defaults.REST_METRICS_PORT,
        gt=0,
        validation_alias="UMBOD_REST_METRICS_PORT",
    )
    mcp_port: int = Field(default=defaults.MCP_PORT, validation_alias="UMBOD_MCP_PORT")
    mcp_metrics_port: int = Field(
        default=defaults.MCP_METRICS_PORT,
        gt=0,
        validation_alias="UMBOD_MCP_METRICS_PORT",
    )
    mcp_messaging_transport: Literal["http", "sql"] = Field(
        default="http",
        validation_alias="UMBOD_MCP_MESSAGING_TRANSPORT",
    )
    mcp_tool_exposure: str = Field(
        default=defaults.MCP_TOOL_EXPOSURE_MODE,
        validation_alias="UMBOD_MCP_TOOL_EXPOSURE",
    )
    mcp_code_execution_timeout_seconds: float = Field(
        default=defaults.MCP_CODE_EXECUTION_TIMEOUT_SECONDS,
        validation_alias="UMBOD_MCP_CODE_EXECUTION_TIMEOUT_SECONDS",
    )
    mcp_maximum_uploaded_file_bytes: int = Field(
        default=defaults.MCP_MAXIMUM_UPLOADED_FILE_BYTES,
        gt=0,
        validation_alias="UMBOD_MCP_MAXIMUM_UPLOADED_FILE_BYTES",
    )
    mcp_require_public_ip: bool = Field(
        default=defaults.MCP_REQUIRE_PUBLIC_IP,
        validation_alias="UMBOD_MCP_REQUIRE_PUBLIC_IP",
        description="Require public IP addresses for MCP endpoint checks and personal downstream connections.",
    )
    mcp_downstream_oauth_enabled: bool = Field(
        default=False,
        validation_alias="UMBOD_MCP_DOWNSTREAM_OAUTH_ENABLED",
        description="Allow stored per-connection OAuth credentials for downstream MCP servers.",
    )
    mcp_downstream_discovery_enabled: bool = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_ENABLED,
        validation_alias="UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED",
    )
    mcp_downstream_discovery_timeout_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_TIMEOUT_SECONDS,
        validation_alias="UMBOD_MCP_DOWNSTREAM_DISCOVERY_TIMEOUT_SECONDS",
    )
    mcp_downstream_refresh_interval_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_REFRESH_INTERVAL_SECONDS,
        validation_alias="UMBOD_MCP_DOWNSTREAM_REFRESH_INTERVAL_SECONDS",
    )
    mcp_downstream_discovery_concurrency: int = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_CONCURRENCY,
        validation_alias="UMBOD_MCP_DOWNSTREAM_DISCOVERY_CONCURRENCY",
    )
    mcp_downstream_discovery_jitter_ratio: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_JITTER_RATIO,
        validation_alias="UMBOD_MCP_DOWNSTREAM_DISCOVERY_JITTER_RATIO",
    )
    mcp_downstream_discovery_maximum_backoff_seconds: float = Field(
        default=defaults.MCP_DOWNSTREAM_DISCOVERY_MAXIMUM_BACKOFF_SECONDS,
        validation_alias="UMBOD_MCP_DOWNSTREAM_DISCOVERY_MAXIMUM_BACKOFF_SECONDS",
    )
    mcp_stateless_http: bool = Field(
        default=False,
        validation_alias="UMBOD_MCP_STATELESS_HTTP",
    )
    mcp_auth_debug_enabled: bool = Field(
        default=False,
        validation_alias="UMBOD_MCP_AUTH_DEBUG_ENABLED",
    )
    mcp_test_user_email: str = Field(
        default=defaults.MCP_TEST_USER_EMAIL,
        validation_alias="UMBOD_MCP_TEST_USER_EMAIL",
    )
    mcp_test_bearer_token: str = Field(
        default=defaults.MCP_TEST_BEARER_TOKEN,
        validation_alias="UMBOD_MCP_TEST_BEARER_TOKEN",
    )
    mcp_test_user_group: str = Field(
        default=defaults.MCP_TEST_USER_GROUP,
        validation_alias="UMBOD_MCP_TEST_USER_GROUP",
    )
    mcp_administrator_hosting: Literal["shared", "separate"] = "separate"
    mcp_administrator_host: str = "127.0.0.1"
    mcp_administrator_port: int = 8013
    mcp_administrator_base_url: str = "http://localhost:8013"
    feature_mcp_administrator_enabled: bool = Field(
        default=True,
        validation_alias="UMBOD_FEATURE_MCP_ADMINISTRATOR_ENABLED",
    )

    admin_jwt_header_name: str = Field(
        default=defaults.ADMIN_JWT_HEADER_NAME,
        validation_alias="UMBOD_ADMIN_JWT_HEADER",
    )
    user_profile_mode: Literal["access_claims", "id_token"] = "access_claims"
    user_profile_jwt_header: str = "X-Auth-Request-ID-Token"
    user_profile_name_claim: str = "name"
    user_profile_email_claim: str = "email"
    user_profile_picture_claim: str = "picture"

    admin_debug_enabled: bool = Field(
        default=False,
        validation_alias="UMBOD_ADMIN_AUTHENTICATION_DEBUG_ENABLED",
    )
    admin_simulated_admin: bool = Field(
        default=True,
        validation_alias="UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN",
    )
    admin_simulated_user_email: str = Field(
        default=defaults.ADMIN_SIMULATED_USER_EMAIL,
        validation_alias="UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_EMAIL",
    )
    admin_simulated_user_name: str = Field(
        default=defaults.ADMIN_SIMULATED_USER_NAME,
        validation_alias="UMBOD_ADMIN_AUTHENTICATION_SIMULATED_USER_NAME",
    )

    @field_validator("telemetry_analytics_sqlite_path")
    @classmethod
    def validate_analytics_sqlite_path(cls, value: str) -> str:
        return validate_telemetry_analytics_sqlite_path(value)

    @field_validator("filesystem_content_directory", mode="before")
    @classmethod
    def validate_filesystem_content_directory(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            raise ValueError("Filesystem content directory must not be blank")
        return value

    @field_validator("oidc_required_scopes", mode="before")
    @classmethod
    def _parse_required_scopes(cls, value: str | list[str]) -> list[str]:
        return _parse_comma_separated_values(value)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        return _parse_comma_separated_values(value)

    @model_validator(mode="wrap")
    @classmethod
    def redact_validation_inputs(cls, value: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        return validate_without_error_inputs(value, handler)
