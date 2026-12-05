from pathlib import Path

from umbod.config import defaults
from umbod.config.app import (
    AdminAuthConfig,
    AppConfig,
    ConnectorSecurityConfig,
    InMemoryConnectorStoreConfig,
    PersistenceConfig,
    PostgreSQLConnectorStoreConfig,
    SQLiteConnectorStoreConfig,
    CorsConfig,
    EndpointsConfig,
    FeatureTogglesConfig,
    FilesystemContentConfig,
    FilesystemRuntimeConfig,
    InMemoryFilesystemContentConfig,
    S3FilesystemContentConfig,
    LocalFilesystemContentConfig,
    McpAdministratorConfig,
    McpConfig,
    OAuthStorageConfig,
    OidcConfig,
    OpenApiConnectorConfig,
    OtlpReceiverConfig,
    PersonalConnectionsConfig,
    CleanupConfig,
    RestConfig,
    RuntimeConfig,
    TelemetryAnalyticsConfig,
    UserProfileConfig,
)
from umbod.config.operator import OperatorSettings
from umbod.config.validate import resolve_local_test_subject
from umbod.config.personal_connection_policy import (
    resolve_personal_connections_enabled,
    resolve_personal_connections_oauth_enabled,
)
from umbod.config.secret_derivation import derive_secret
from umbod.config.validate import _OIDC_AUTH_RECIPES
from umbod.core.usage.config import PersonalUsageConfig

_PROVIDER_BY_RECIPE = {
    "auth0": "auth0",
    "entra": "azure_entra_id",
    "google": "google",
}


def _default_permission_claim(auth_recipe: str) -> str:
    if auth_recipe == "auth0":
        return defaults.AUTH0_PERMISSION_GROUP_CLAIM
    return defaults.PERMISSION_GROUP_CLAIM


def _admin_membership_claim(operator: OperatorSettings, auth_recipe: str) -> str:
    if operator.admin_membership_claim is not None:
        return operator.admin_membership_claim
    return _default_permission_claim(auth_recipe)


def _mcp_permission_claim(operator: OperatorSettings, auth_recipe: str) -> str:
    if operator.mcp_permission_claim is not None:
        return operator.mcp_permission_claim
    return _default_permission_claim(auth_recipe)


def _sqlite_path(operator: OperatorSettings) -> str:
    if operator.connector_store_sqlite_path is not None:
        return operator.connector_store_sqlite_path
    return f"{operator.data_dir.rstrip('/')}/umbod.sqlite3"


def _oauth_storage_directory(operator: OperatorSettings) -> str:
    if operator.oauth_storage_directory is not None:
        return operator.oauth_storage_directory
    return f"{operator.data_dir.rstrip('/')}/fastmcp-oauth"


def _filesystem_content_directory(operator: OperatorSettings) -> Path:
    if operator.filesystem_content_directory is not None:
        return Path(operator.filesystem_content_directory).expanduser()
    return Path(operator.data_dir).expanduser() / "filesystem-content"


def _filesystem_content(operator: OperatorSettings) -> FilesystemContentConfig:
    if operator.filesystem_content_backend == "s3":
        return S3FilesystemContentConfig(
            bucket=operator.filesystem_s3_bucket,
            region=operator.filesystem_s3_region,
            endpoint_url=operator.filesystem_s3_endpoint_url,
            prefix=operator.filesystem_s3_prefix,
            addressing_style=operator.filesystem_s3_addressing_style,
        )
    return LocalFilesystemContentConfig(
        directory=_filesystem_content_directory(operator)
    )


def _cors_origins(operator: OperatorSettings) -> list[str]:
    if operator.cors_origins:
        return operator.cors_origins
    return [operator.public_site_origin]


def _purpose_secret(root_secret: str, purpose: str) -> str:
    if not root_secret.strip():
        return ""
    return derive_secret(root_secret, purpose)


def _derived_jwks_url(operator: OperatorSettings, auth_recipe: str) -> str:
    if operator.admin_jwks_url:
        return operator.admin_jwks_url
    if auth_recipe == "auth0":
        return f"https://{operator.oidc_domain}/.well-known/jwks.json"
    if auth_recipe == "entra":
        return f"https://login.microsoftonline.com/{operator.oidc_tenant_id}/discovery/v2.0/keys"
    if auth_recipe == "google":
        return "https://www.googleapis.com/oauth2/v3/certs"
    return ""


def _derived_config_url(operator: OperatorSettings, auth_recipe: str) -> str:
    if operator.oidc_config_url:
        return operator.oidc_config_url
    if auth_recipe == "auth0":
        return f"https://{operator.oidc_domain}/.well-known/openid-configuration"
    return ""


def _derived_issuer_url(operator: OperatorSettings, auth_recipe: str) -> str:
    if operator.oidc_issuer_url.strip():
        return operator.oidc_issuer_url
    if auth_recipe == "auth0" and operator.oidc_domain.strip():
        return f"https://{operator.oidc_domain}/"
    return ""


def _build_admin_auth(operator: OperatorSettings, auth_recipe: str) -> AdminAuthConfig:
    environment = "production" if operator.profile == "production" else "development"
    mode = (
        "disabled"
        if auth_recipe == "none"
        else "simulation"
        if auth_recipe == "dev"
        else "jwt"
    )
    return AdminAuthConfig(
        environment=environment,
        mode=mode,
        jwt_header_name=operator.admin_jwt_header_name,
        jwks_url=_derived_jwks_url(operator, auth_recipe),
        membership_claim=_admin_membership_claim(operator, auth_recipe),
        required_membership=operator.admin_group,
        simulated_admin=operator.admin_simulated_admin,
        simulated_user_id=(
            resolve_local_test_subject(operator)
            if auth_recipe == "dev"
            else defaults.ADMIN_SIMULATED_USER_ID
        ),
        simulated_user_email=operator.admin_simulated_user_email,
        simulated_user_name=operator.admin_simulated_user_name,
        debug_enabled=operator.admin_debug_enabled,
    )


def _build_mcp(operator: OperatorSettings, auth_recipe: str) -> McpConfig:
    return McpConfig(
        port=operator.mcp_port,
        metrics_port=operator.mcp_metrics_port,
        messaging_transport=operator.mcp_messaging_transport,
        connector_tool_exposure_mode=operator.mcp_tool_exposure,
        connector_code_execution_timeout_seconds=operator.mcp_code_execution_timeout_seconds,
        maximum_uploaded_file_bytes=operator.mcp_maximum_uploaded_file_bytes,
        require_public_ip=operator.mcp_require_public_ip,
        downstream_oauth_enabled=operator.mcp_downstream_oauth_enabled,
        downstream_discovery_enabled=operator.mcp_downstream_discovery_enabled,
        downstream_discovery_timeout_seconds=operator.mcp_downstream_discovery_timeout_seconds,
        downstream_refresh_interval_seconds=operator.mcp_downstream_refresh_interval_seconds,
        downstream_discovery_concurrency=operator.mcp_downstream_discovery_concurrency,
        downstream_discovery_jitter_ratio=operator.mcp_downstream_discovery_jitter_ratio,
        downstream_discovery_maximum_backoff_seconds=operator.mcp_downstream_discovery_maximum_backoff_seconds,
        auth_mode=(
            "none"
            if auth_recipe == "none"
            else "single_test_user"
            if auth_recipe == "dev"
            else "oidc"
        ),
        test_user_email=operator.mcp_test_user_email,
        test_bearer_token=operator.mcp_test_bearer_token if auth_recipe == "dev" else "",
        test_user_group=operator.mcp_test_user_group,
        permission_group_claim=_mcp_permission_claim(operator, auth_recipe),
        auth_debug_enabled=operator.mcp_auth_debug_enabled,
        stateless_http=operator.mcp_stateless_http,
    )


def _build_oidc(operator: OperatorSettings, auth_recipe: str) -> OidcConfig:
    if auth_recipe not in _OIDC_AUTH_RECIPES:
        return OidcConfig(issuer_url=operator.oidc_issuer_url)
    return OidcConfig(
        provider=_PROVIDER_BY_RECIPE[auth_recipe],
        config_url=_derived_config_url(operator, auth_recipe),
        issuer_url=_derived_issuer_url(operator, auth_recipe),
        client_id=operator.oidc_client_id,
        client_secret=operator.oidc_client_secret,
        audience=operator.oidc_audience,
        tenant_id=operator.oidc_tenant_id,
        required_scopes=operator.oidc_required_scopes,
        jwt_signing_key=_purpose_secret(operator.root_secret, "jwt-signing"),
    )


def _build_connector_store(operator: OperatorSettings) -> PersistenceConfig:
    if operator.connector_store == "postgresql":
        return PostgreSQLConnectorStoreConfig(
            dsn=operator.connector_store_postgresql_dsn,
            schema=operator.connector_store_postgresql_schema,
        )
    sqlite_path = _sqlite_path(operator)
    if operator.connector_store == "sqlite":
        return SQLiteConnectorStoreConfig(sqlite_path=sqlite_path)
    return InMemoryConnectorStoreConfig(sqlite_path=sqlite_path)


def assemble_app_config(operator: OperatorSettings, auth_recipe: str) -> AppConfig:
    connector_store = _build_connector_store(operator)
    connector_security = ConnectorSecurityConfig(
        configuration_secret=_purpose_secret(
            operator.root_secret, "connector-configuration"
        ),
        approval_state_key=_purpose_secret(operator.root_secret, "connector-approval-state"),
    )
    selection_enabled = resolve_personal_connections_enabled(operator)
    return AppConfig(
        runtime=RuntimeConfig(
            app_name=operator.app_name,
            log_level=operator.log_level,
            access_log_enabled=operator.access_log_enabled,
            profile=operator.profile,
            auth=auth_recipe,
        ),
        endpoints=EndpointsConfig(
            collector_base_url=operator.otlp_public_base_url,
            site_base_url=operator.public_site_origin,
            api_base_url=operator.public_api_origin,
            private_api_base_url=operator.internal_api_origin,
            mcp_base_url=operator.public_mcp_origin,
        ),
        rest=RestConfig(
            port=operator.rest_port, metrics_port=operator.rest_metrics_port
        ),
        otlp_receiver=OtlpReceiverConfig(
            host=operator.otlp_host,
            port=operator.otlp_port,
            enabled=operator.otlp_enabled,
            bearer_token=operator.otlp_bearer_token,
            allow_unauthenticated=operator.otlp_allow_unauthenticated,
            max_request_bytes=operator.otlp_max_request_bytes,
        ),
        personal_connections=PersonalConnectionsConfig(
            enabled=selection_enabled,
            identity_namespace=operator.personal_connections_identity_namespace,
            oauth_enabled=resolve_personal_connections_oauth_enabled(
                operator, selection_enabled, connector_store, connector_security
            ),
        ),
        mcp=_build_mcp(operator, auth_recipe),
        mcp_administrator=McpAdministratorConfig(
            hosting=operator.mcp_administrator_hosting,
            host=operator.mcp_administrator_host,
            port=operator.mcp_administrator_port,
            base_url=operator.mcp_administrator_base_url,
        ),
        oidc=_build_oidc(operator, auth_recipe),
        oauth_storage=OAuthStorageConfig(
            directory=_oauth_storage_directory(operator),
            encryption_key=_purpose_secret(operator.root_secret, "oauth-token-storage"),
        ),
        connector_security=connector_security,
        connector_store=connector_store,
        cleanup=CleanupConfig(job_timeout_seconds=operator.cleanup_job_timeout_seconds),
        personal_usage=PersonalUsageConfig(
            enabled=operator.personal_usage_enabled,
            queue_capacity=operator.personal_usage_queue_capacity,
            max_record_bytes=operator.personal_usage_max_record_bytes,
            batch_size=operator.personal_usage_batch_size,
            flush_interval_seconds=operator.personal_usage_flush_interval_seconds,
            write_timeout_seconds=operator.personal_usage_write_timeout_seconds,
            max_retries=operator.personal_usage_max_retries,
            shutdown_timeout_seconds=operator.personal_usage_shutdown_timeout_seconds,
            retention_days=operator.personal_usage_retention_days,
        ),
        telemetry_analytics=TelemetryAnalyticsConfig(
            enabled=operator.telemetry_analytics_enabled,
            sqlite_path=operator.telemetry_analytics_sqlite_path,
            raw_archive_enabled=operator.telemetry_analytics_raw_archive_enabled,
            raw_archive_retention_days=operator.telemetry_analytics_raw_archive_retention_days,
        ),
        filesystem=FilesystemRuntimeConfig(
            enabled=operator.filesystem_enabled,
            require_mcp_file_deletion_approval=operator.require_mcp_file_deletion_approval,
            content=(
                _filesystem_content(operator)
                if operator.filesystem_enabled
                else InMemoryFilesystemContentConfig()
            ),
            upload_max_bytes=operator.filesystem_upload_max_bytes,
            preview_max_bytes=operator.filesystem_preview_max_bytes,
        ),
        openapi_connectors=OpenApiConnectorConfig(
            json_import_max_bytes=operator.openapi_json_import_max_bytes,
            url_retrieval_timeout_seconds=operator.openapi_url_retrieval_timeout_seconds,
            execution_connect_timeout_seconds=operator.openapi_execution_connect_timeout_seconds,
            execution_read_timeout_seconds=operator.openapi_execution_read_timeout_seconds,
            execution_write_timeout_seconds=operator.openapi_execution_write_timeout_seconds,
            execution_pool_timeout_seconds=operator.openapi_execution_pool_timeout_seconds,
        ),
        cors=CorsConfig(origins=_cors_origins(operator)),
        feature_toggles=FeatureTogglesConfig(
            mcp_administrator_enabled=operator.feature_mcp_administrator_enabled,
        ),
        admin_authentication=_build_admin_auth(operator, auth_recipe),
        user_profile=UserProfileConfig(
            mode=operator.user_profile_mode,
            jwt_header_name=operator.user_profile_jwt_header,
            name_claim=operator.user_profile_name_claim,
            email_claim=operator.user_profile_email_claim,
            picture_claim=operator.user_profile_picture_claim,
        ),
    )
