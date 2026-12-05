from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, Union

from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.config.app import AppConfig

ConfigurationValue = Union[str, int, float, bool, list[str]]
ConfigurationValueType = Literal[
    "string", "integer", "number", "boolean", "string_list"
]


class ConfigurationEntry(Model):
    model_config = ConfigDict(frozen=True)

    variable: str
    label: str
    description: str
    type: ConfigurationValueType
    value: ConfigurationValue


class ConfigurationGroup(Model):
    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    entries: list[ConfigurationEntry]


class InstanceConfiguration(Model):
    model_config = ConfigDict(frozen=True)

    groups: list[ConfigurationGroup]


class InstanceConfigurationInspector(Protocol):
    def inspect(self) -> Sequence[ConfigurationGroup]: ...


@dataclass(frozen=True)
class ConfigurationCatalogEntry:
    group_id: str
    group_label: str
    section: str
    field: str
    variable: str
    label: str
    description: str
    value_type: ConfigurationValueType

    def read(self, config: AppConfig) -> ConfigurationValue:
        return getattr(getattr(config, self.section), self.field)


_SECRET_FIELDS: tuple[tuple[str, str], ...] = (
    ("connector_store", "dsn"),
    ("connector_security", "configuration_secret"),
    ("connector_security", "approval_state_key"),
    ("oidc", "client_secret"),
    ("oidc", "jwt_signing_key"),
    ("oauth_storage", "encryption_key"),
    ("mcp", "test_bearer_token"),
    ("otlp_receiver", "bearer_token"),
)

_CATALOG: tuple[ConfigurationCatalogEntry, ...] = (
    *tuple(
        ConfigurationCatalogEntry(
            "mcp_administrator",
            "MCP administrator",
            "mcp_administrator",
            field,
            f"UMBOD_MCP_ADMINISTRATOR_{field.upper()}",
            label,
            description,
            value_type,
        )
        for field, label, description, value_type in (
            ("hosting", "Hosting", "Shared MCP hosting or a separate administrator listener.", "string"),
            ("host", "Host", "Bind address for the separate administrator listener.", "string"),
            ("port", "Port", "Port for the separate administrator listener.", "integer"),
            ("base_url", "Base URL", "Public origin of the separate administrator listener.", "string"),
        )
    ),
    ConfigurationCatalogEntry(
        "telemetry_analytics",
        "Telemetry analytics",
        "telemetry_analytics",
        "enabled",
        "UMBOD_TELEMETRY_ANALYTICS_ENABLED",
        "Enabled",
        "Whether independent SQLite telemetry analytics storage is enabled.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "telemetry_analytics",
        "Telemetry analytics",
        "telemetry_analytics",
        "sqlite_path",
        "UMBOD_TELEMETRY_ANALYTICS_SQLITE_PATH",
        "SQLite path",
        "Independent analytics database file, separate from application persistence.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "telemetry_analytics",
        "Telemetry analytics",
        "telemetry_analytics",
        "raw_archive_enabled",
        "UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_ENABLED",
        "Raw log archive enabled",
        "Whether accepted OTLP log batches are archived for operator replay.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "telemetry_analytics",
        "Telemetry analytics",
        "telemetry_analytics",
        "raw_archive_retention_days",
        "UMBOD_TELEMETRY_ANALYTICS_RAW_ARCHIVE_RETENTION_DAYS",
        "Raw log archive retention (days)",
        "How many days archived OTLP log batches remain available for operator replay.",
        "integer",
    ),
    ConfigurationCatalogEntry(
        "personal_connections",
        "Personal connections",
        "personal_connections",
        "oauth_enabled",
        "UMBOD_PERSONAL_CONNECTIONS_OAUTH_ENABLED",
        "Personal OAuth authorization",
        "Whether durable personal OAuth authorization is enabled; execution remains unavailable.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "personal_connections",
        "Personal connections",
        "personal_connections",
        "enabled",
        "UMBOD_PERSONAL_CONNECTIONS_ENABLED",
        "Enabled",
        "Whether authenticated personal selection is enabled; execution remains unavailable.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "personal_connections",
        "Personal connections",
        "personal_connections",
        "identity_namespace",
        "UMBOD_PERSONAL_CONNECTIONS_IDENTITY_NAMESPACE",
        "Identity namespace",
        "Operator-controlled canonical ownership authority.",
        "string",
    ),
    *tuple(
        ConfigurationCatalogEntry(
            "user_profile",
            "User profile",
            "user_profile",
            field,
            variable,
            label,
            description,
            "string",
        )
        for field, variable, label, description in (
            (
                "mode",
                "UMBOD_USER_PROFILE_MODE",
                "Profile mode",
                "Optional enrichment from access claims or a verified ID token.",
            ),
            (
                "jwt_header_name",
                "UMBOD_USER_PROFILE_JWT_HEADER",
                "ID-token header",
                "Dedicated profile header without Authorization fallback.",
            ),
            (
                "name_claim",
                "UMBOD_USER_PROFILE_NAME_CLAIM",
                "Name claim",
                "Literal profile display-name claim key.",
            ),
            (
                "email_claim",
                "UMBOD_USER_PROFILE_EMAIL_CLAIM",
                "Email claim",
                "Literal profile email claim key.",
            ),
            (
                "picture_claim",
                "UMBOD_USER_PROFILE_PICTURE_CLAIM",
                "Picture claim",
                "Literal profile picture claim key.",
            ),
        )
    ),
    *tuple(
        ConfigurationCatalogEntry(
            "telemetry",
            "Telemetry ingestion",
            "otlp_receiver",
            field,
            variable,
            label,
            description,
            value_type,
        )
        for field, variable, label, description, value_type in (
            (
                "enabled",
                "UMBOD_OTLP_ENABLED",
                "Enabled",
                "Whether OTLP JSON ingestion is enabled.",
                "boolean",
            ),
            (
                "allow_unauthenticated",
                "UMBOD_OTLP_ALLOW_UNAUTHENTICATED",
                "Local unauthenticated access",
                "Explicit local-only unauthenticated ingestion.",
                "boolean",
            ),
            (
                "max_request_bytes",
                "UMBOD_OTLP_MAX_REQUEST_BYTES",
                "Maximum batch size",
                "Maximum wire and decompressed request size in bytes.",
                "integer",
            ),
        )
    ),
    ConfigurationCatalogEntry(
        "runtime",
        "Runtime",
        "runtime",
        "app_name",
        "UMBOD_APP_NAME",
        "Application name",
        "Name used to identify this Umbod instance.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "runtime",
        "Runtime",
        "runtime",
        "log_level",
        "UMBOD_LOG_LEVEL",
        "Log level",
        "Minimum severity emitted by application logging.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "runtime",
        "Runtime",
        "runtime",
        "access_log_enabled",
        "UMBOD_ACCESS_LOG_ENABLED",
        "HTTP access logs",
        "Emit HTTP access logs without client addresses, request paths, or query strings.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "endpoints",
        "Endpoints",
        "endpoints",
        "collector_base_url",
        "UMBOD_OTLP_PUBLIC_BASE_URL",
        "Public collector base URL",
        "Advertised collector base URL for authenticated telemetry setup.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "endpoints",
        "Endpoints",
        "endpoints",
        "site_base_url",
        "UMBOD_PUBLIC_SITE_ORIGIN",
        "Public site origin",
        "Public origin used for the Umbod web interface.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "endpoints",
        "Endpoints",
        "endpoints",
        "api_base_url",
        "UMBOD_PUBLIC_API_ORIGIN",
        "Public API origin",
        "Public origin used to reach the REST API.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "endpoints",
        "Endpoints",
        "endpoints",
        "mcp_base_url",
        "UMBOD_PUBLIC_MCP_ORIGIN",
        "Public MCP origin",
        "Public origin used to reach the MCP service.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "features",
        "Features",
        "feature_toggles",
        "mcp_administrator_enabled",
        "UMBOD_FEATURE_MCP_ADMINISTRATOR_ENABLED",
        "MCP administrator enabled",
        "Whether MCP administrator tools are available.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "connector_tool_exposure_mode",
        "UMBOD_MCP_TOOL_EXPOSURE",
        "Tool exposure mode",
        "How connector tools are exposed through MCP.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "connector_code_execution_timeout_seconds",
        "UMBOD_MCP_CODE_EXECUTION_TIMEOUT_SECONDS",
        "Code execution timeout",
        "Maximum connector code execution time in seconds.",
        "number",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "maximum_uploaded_file_bytes",
        "UMBOD_MCP_MAXIMUM_UPLOADED_FILE_BYTES",
        "Maximum uploaded file size",
        "Maximum connector file input size in bytes.",
        "integer",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "require_public_ip",
        "UMBOD_MCP_REQUIRE_PUBLIC_IP",
        "Require public MCP addresses",
        "Require public IP addresses for endpoint checks and personal downstream MCP connections.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_discovery_enabled",
        "UMBOD_MCP_DOWNSTREAM_DISCOVERY_ENABLED",
        "Downstream discovery enabled",
        "Whether downstream MCP discovery is enabled.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_discovery_timeout_seconds",
        "UMBOD_MCP_DOWNSTREAM_DISCOVERY_TIMEOUT_SECONDS",
        "Discovery timeout",
        "Maximum downstream discovery time in seconds.",
        "number",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_refresh_interval_seconds",
        "UMBOD_MCP_DOWNSTREAM_REFRESH_INTERVAL_SECONDS",
        "Refresh interval",
        "Interval between downstream refreshes in seconds.",
        "number",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_discovery_concurrency",
        "UMBOD_MCP_DOWNSTREAM_DISCOVERY_CONCURRENCY",
        "Discovery concurrency",
        "Maximum concurrent downstream discovery operations.",
        "integer",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_discovery_jitter_ratio",
        "UMBOD_MCP_DOWNSTREAM_DISCOVERY_JITTER_RATIO",
        "Discovery jitter ratio",
        "Jitter applied to downstream discovery scheduling.",
        "number",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "downstream_discovery_maximum_backoff_seconds",
        "UMBOD_MCP_DOWNSTREAM_DISCOVERY_MAXIMUM_BACKOFF_SECONDS",
        "Maximum discovery backoff",
        "Maximum downstream discovery backoff in seconds.",
        "number",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "permission_group_claim",
        "UMBOD_MCP_PERMISSION_CLAIM",
        "Permission group claim",
        "Token claim containing MCP permission groups.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "auth_debug_enabled",
        "UMBOD_MCP_AUTH_DEBUG_ENABLED",
        "Authentication debug enabled",
        "Whether MCP authentication debug behavior is enabled.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "mcp",
        "MCP",
        "mcp",
        "stateless_http",
        "UMBOD_MCP_STATELESS_HTTP",
        "Stateless HTTP",
        "Whether MCP HTTP transport operates without session state.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "runtime",
        "auth",
        "UMBOD_AUTH",
        "Authentication recipe",
        "Configured authentication recipe.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "config_url",
        "UMBOD_OIDC_CONFIG_URL",
        "Configuration URL",
        "OpenID Connect discovery configuration URL.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "issuer_url",
        "UMBOD_OIDC_ISSUER_URL",
        "Issuer URL",
        "Expected OpenID Connect token issuer.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "client_id",
        "UMBOD_OIDC_CLIENT_ID",
        "Client ID",
        "Public OpenID Connect client identifier.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "audience",
        "UMBOD_OIDC_AUDIENCE",
        "Audience",
        "Expected OpenID Connect token audience.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "tenant_id",
        "UMBOD_OIDC_TENANT_ID",
        "Tenant ID",
        "Identity-provider tenant identifier.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "identity",
        "Identity provider",
        "oidc",
        "required_scopes",
        "UMBOD_OIDC_REQUIRED_SCOPES",
        "Required scopes",
        "OpenID Connect scopes required by the instance.",
        "string_list",
    ),
    ConfigurationCatalogEntry(
        "storage",
        "Storage",
        "connector_store",
        "type",
        "UMBOD_CONNECTOR_STORE",
        "Connector store",
        "Persistence backend used for application data.",
        "string",
    ),
    ConfigurationCatalogEntry(
        "filesystem",
        "Filesystem",
        "filesystem",
        "enabled",
        "UMBOD_FILESYSTEM_ENABLED",
        "Filesystem enabled",
        "Whether this instance has the filesystem: its MCP tools, file API, and Files page.",
        "boolean",
    ),
    ConfigurationCatalogEntry(
        "filesystem",
        "Filesystem",
        "filesystem",
        "preview_max_bytes",
        "UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES",
        "Maximum preview size",
        "Maximum filesystem preview and MCP file resource read size in bytes.",
        "integer",
    ),
    ConfigurationCatalogEntry(
        "filesystem",
        "Filesystem",
        "filesystem",
        "upload_max_bytes",
        "UMBOD_FILESYSTEM_UPLOAD_MAX_BYTES",
        "Maximum upload size",
        "Maximum filesystem file upload size in bytes.",
        "integer",
    ),
    ConfigurationCatalogEntry(
        "openapi",
        "OpenAPI connectors",
        "openapi_connectors",
        "json_import_max_bytes",
        "UMBOD_OPENAPI_JSON_IMPORT_MAX_BYTES",
        "Maximum import size",
        "Maximum accepted OpenAPI JSON import size in bytes.",
        "integer",
    ),
    *tuple(
        ConfigurationCatalogEntry(
            "openapi",
            "OpenAPI connectors",
            "openapi_connectors",
            field,
            f"UMBOD_OPENAPI_{variable}",
            label,
            description,
            "number",
        )
        for field, variable, label, description in (
            (
                "url_retrieval_timeout_seconds",
                "URL_RETRIEVAL_TIMEOUT_SECONDS",
                "URL retrieval timeout",
                "Maximum OpenAPI URL retrieval time in seconds.",
            ),
            (
                "execution_connect_timeout_seconds",
                "EXECUTION_CONNECT_TIMEOUT_SECONDS",
                "Connect timeout",
                "OpenAPI execution connection timeout in seconds.",
            ),
            (
                "execution_read_timeout_seconds",
                "EXECUTION_READ_TIMEOUT_SECONDS",
                "Read timeout",
                "OpenAPI execution read timeout in seconds.",
            ),
            (
                "execution_write_timeout_seconds",
                "EXECUTION_WRITE_TIMEOUT_SECONDS",
                "Write timeout",
                "OpenAPI execution write timeout in seconds.",
            ),
            (
                "execution_pool_timeout_seconds",
                "EXECUTION_POOL_TIMEOUT_SECONDS",
                "Pool timeout",
                "OpenAPI execution pool timeout in seconds.",
            ),
        )
    ),
    ConfigurationCatalogEntry(
        "security",
        "Security posture",
        "cors",
        "origins",
        "UMBOD_CORS_ORIGINS",
        "CORS origins",
        "Origins allowed to make cross-origin requests.",
        "string_list",
    ),
    ConfigurationCatalogEntry(
        "security",
        "Security posture",
        "runtime",
        "profile",
        "UMBOD_PROFILE",
        "Deployment profile",
        "Configured deployment profile.",
        "string",
    ),
    *tuple(
        ConfigurationCatalogEntry(
            "security",
            "Security posture",
            "admin_authentication",
            field,
            variable,
            label,
            description,
            value_type,
        )
        for field, variable, label, description, value_type in (
            (
                "jwt_header_name",
                "UMBOD_ADMIN_JWT_HEADER",
                "JWT header",
                "Request header carrying administrator authentication.",
                "string",
            ),
            (
                "jwks_url",
                "UMBOD_ADMIN_JWKS_URL",
                "JWKS URL",
                "URL used to retrieve token verification keys.",
                "string",
            ),
            (
                "membership_claim",
                "UMBOD_ADMIN_MEMBERSHIP_CLAIM",
                "Membership claim",
                "Token claim containing administrator memberships.",
                "string",
            ),
            (
                "required_membership",
                "UMBOD_ADMIN_GROUP",
                "Required membership",
                "Membership required to access administration.",
                "string",
            ),
            (
                "debug_enabled",
                "UMBOD_ADMIN_AUTHENTICATION_DEBUG_ENABLED",
                "Authentication debug enabled",
                "Whether administrator authentication debugging is enabled.",
                "boolean",
            ),
        )
    ),
)


class AppConfigInspector:
    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def inspect(self) -> Sequence[ConfigurationGroup]:
        groups: list[ConfigurationGroup] = []
        for catalog_entry in _CATALOG:
            if not groups or groups[-1].id != catalog_entry.group_id:
                groups.append(
                    ConfigurationGroup(
                        id=catalog_entry.group_id,
                        label=catalog_entry.group_label,
                        entries=[],
                    )
                )
            groups[-1].entries.append(
                ConfigurationEntry(
                    variable=catalog_entry.variable,
                    label=catalog_entry.label,
                    description=catalog_entry.description,
                    type=catalog_entry.value_type,
                    value=catalog_entry.read(self._config),
                )
            )
        return groups


def inspect_app_config(config: AppConfig) -> InstanceConfiguration:
    return InstanceConfiguration(groups=list(AppConfigInspector(config).inspect()))


def safe_app_config_dump(config: AppConfig) -> dict[str, dict[str, ConfigurationValue]]:
    result: dict[str, dict[str, ConfigurationValue]] = config.model_dump(mode="json")
    for section, field in _SECRET_FIELDS:
        result[section].pop(field, None)
    return result
