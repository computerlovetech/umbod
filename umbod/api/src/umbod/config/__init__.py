from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from umbod.config.app import (
        AdminAuthConfig,
        AppConfig,
        ConnectorSecurityConfig,
        ConnectorStoreConfig,
        CorsConfig,
        InMemoryConnectorStoreConfig,
        EndpointsConfig,
        FeatureTogglesConfig,
        FilesystemContentConfig,
        FilesystemRuntimeConfig,
        InMemoryFilesystemContentConfig,
        LocalFilesystemContentConfig,
        S3FilesystemContentConfig,
        McpAdministratorConfig,
        McpConfig,
        OAuthStorageConfig,
        OidcConfig,
        OpenApiConnectorConfig,
        OtlpReceiverConfig,
        PersistenceConfig,
        PostgreSQLConnectorStoreConfig,
        RestConfig,
        RuntimeConfig,
        SQLiteConnectorStoreConfig,
        TelemetryAnalyticsConfig,
        UserProfileConfig,
    )
    from umbod.config.derive import (
        build_app_config,
        load_app_config,
        load_app_config_without_env_file,
        load_server_app_config,
        redact_app_config,
        resolve_auth_recipe,
    )
    from umbod.config.inspection import (
        AppConfigInspector,
        InstanceConfiguration,
        InstanceConfigurationInspector,
        inspect_app_config,
        safe_app_config_dump,
    )
    from umbod.config.operator import OperatorSettings
    from umbod.core.usage.config import PersonalUsageConfig

__all__ = [
    "AdminAuthConfig",
    "AppConfig",
    "AppConfigInspector",
    "ConnectorSecurityConfig",
    "ConnectorStoreConfig",
    "CorsConfig",
    "EndpointsConfig",
    "FeatureTogglesConfig",
    "FilesystemContentConfig",
    "FilesystemRuntimeConfig",
    "InMemoryFilesystemContentConfig",
    "LocalFilesystemContentConfig",
    "S3FilesystemContentConfig",
    "InMemoryConnectorStoreConfig",
    "InstanceConfiguration",
    "InstanceConfigurationInspector",
    "McpAdministratorConfig",
    "McpConfig",
    "OAuthStorageConfig",
    "OidcConfig",
    "OpenApiConnectorConfig",
    "OperatorSettings",
    "OtlpReceiverConfig",
    "PersistenceConfig",
    "PostgreSQLConnectorStoreConfig",
    "PersonalUsageConfig",
    "RestConfig",
    "RuntimeConfig",
    "SQLiteConnectorStoreConfig",
    "TelemetryAnalyticsConfig",
    "UserProfileConfig",
    "build_app_config",
    "inspect_app_config",
    "load_app_config",
    "load_app_config_without_env_file",
    "load_server_app_config",
    "redact_app_config",
    "resolve_auth_recipe",
    "safe_app_config_dump",
]

_EXPORTS: dict[str, str] = {
    "AdminAuthConfig": ".app",
    "AppConfig": ".app",
    "ConnectorSecurityConfig": ".app",
    "ConnectorStoreConfig": ".app",
    "CorsConfig": ".app",
    "InMemoryConnectorStoreConfig": ".app",
    "EndpointsConfig": ".app",
    "FeatureTogglesConfig": ".app",
    "FilesystemContentConfig": ".app",
    "FilesystemRuntimeConfig": ".app",
    "InMemoryFilesystemContentConfig": ".app",
    "LocalFilesystemContentConfig": ".app",
    "S3FilesystemContentConfig": ".app",
    "McpAdministratorConfig": ".app",
    "McpConfig": ".app",
    "OAuthStorageConfig": ".app",
    "OidcConfig": ".app",
    "OpenApiConnectorConfig": ".app",
    "OtlpReceiverConfig": ".app",
    "PersistenceConfig": ".app",
    "PostgreSQLConnectorStoreConfig": ".app",
    "PersonalUsageConfig": "umbod.core.usage.config",
    "RestConfig": ".app",
    "RuntimeConfig": ".app",
    "SQLiteConnectorStoreConfig": ".app",
    "TelemetryAnalyticsConfig": ".app",
    "UserProfileConfig": ".app",
    "build_app_config": ".derive",
    "load_app_config": ".derive",
    "load_app_config_without_env_file": ".derive",
    "load_server_app_config": ".derive",
    "redact_app_config": ".derive",
    "resolve_auth_recipe": ".derive",
    "AppConfigInspector": ".inspection",
    "InstanceConfiguration": ".inspection",
    "InstanceConfigurationInspector": ".inspection",
    "inspect_app_config": ".inspection",
    "safe_app_config_dump": ".inspection",
    "OperatorSettings": ".operator",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
