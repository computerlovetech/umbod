from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from umbod.infrastructure.filesystem.content_settings import (
        FilesystemContentConfig,
        InMemoryFilesystemContentConfig,
        LocalFilesystemContentConfig,
        S3FilesystemContentConfig,
    )
    from umbod.infrastructure.metrics.collector.config import OtlpReceiverConfig
    from umbod.infrastructure.persistence.postgresql.config import (
        PostgreSQLConnectorStoreConfig,
        PostgreSQLOperatorFields,
    )
    from umbod.infrastructure.persistence.settings import (
        ConnectorStoreConfig,
        InMemoryConnectorStoreConfig,
        SQLiteConnectorStoreConfig,
    )
    from umbod.infrastructure.telemetry.sqlite.config import (
        TelemetryAnalyticsConfig,
        validate_telemetry_analytics_sqlite_path,
    )
    from umbod.infrastructure.telemetry.backfill_composition import create_log_archive_backfill, retry_telemetry_projection
    from umbod.infrastructure.telemetry.replay_composition import (
        create_log_archive_replay,
        create_log_archive_replay_with_normalizer,
    )
    from umbod.infrastructure.http import OutboundHttpClientFactory, OutboundHttpClientOptions
    from umbod.infrastructure.http.logging import create_http_log_adapters
    from umbod.infrastructure.mcp.client.proxy import (
        DownstreamMcpProxyClient,
        create_proxy_prompt,
        create_proxy_resource,
        create_proxy_template,
        create_proxy_tool,
    )
    from umbod.infrastructure.mcp.client.shared_composition import (
        DownstreamMcpConnections,
        create_downstream_mcp_client_factory,
        create_downstream_mcp_connections,
        create_downstream_mcp_discovery,
        create_downstream_mcp_probe,
    )
    from umbod.infrastructure.mcp.oauth.personal_composition import (
        SetupProviderFactory,
        create_personal_connector_inventory,
        create_personal_oauth_administration,
        open_personal_refresh_service,
        personal_callback_policy,
        oauth_correlation,
    )
    from umbod.infrastructure.mcp.client.personal_composition import create_personal_mcp_transport
    from umbod.infrastructure.mcp.client.client import is_mcp_client_error
    from umbod.infrastructure.mcp.endpoint_access import open_anonymous_mcp_initialization
    from umbod.infrastructure.mcp.registry import open_official_mcp_registry
    from umbod.infrastructure.mcp.server.compatibility import (
        DiscoveryAliases,
        ServerCompatibility,
        create_openai_events_compatibility,
        create_routed_events_compatibility,
    )
    from umbod.infrastructure.key_value.encrypted_file import create_encrypted_file_key_value
    from umbod.infrastructure.skills.composition import open_github_skill_reader
    from umbod.infrastructure.skills.github_app_secrets import create_github_app_private_key_store
    from umbod.infrastructure.skills.extension_format import to_extension_skill
    from umbod.infrastructure.metrics.mcp.composition import create_mcp_metrics
    from umbod.infrastructure.metrics.rest.composition import (
        create_rest_metrics_recorder,
        create_rest_metrics_http_server,
    )
    from umbod.infrastructure.metrics.collector.composition import (
        create_telemetry_app,
        create_receiver_app_with_registry,
        install_telemetry_receiver,
    )
    from umbod.infrastructure.sdk_connectors import open_sdk_draft_validator
    from umbod.infrastructure.sdk_connectors.installed_selection import create_installed_connector_input
    from umbod.infrastructure.sdk_connectors.installed_sources import read_installed_sources, read_project_sources
    from umbod.infrastructure.sdk_connectors.authenticated_http import SdkHttpBindingFactory
    from umbod.infrastructure.sdk_connectors.https import create_bound_sdk_https_transport
    from umbod.infrastructure.sdk_connectors.oauth import oauth_token_provider
    from umbod.infrastructure.sdk_connectors.offline import open_sdk_tool_runtime

    from umbod.infrastructure.key_value import (
        create_encrypted_webhook_store,
        create_inmemory_key_value_driver,
        create_request_cache,
    )
    from umbod.infrastructure.telemetry import (
        create_configured_analytics_runtime,
        create_disabled_analytics_runtime,
        create_sqlite_analytics_runtime,
    )
    from umbod.infrastructure.persistence.migration_composition import create_database_migrations
    from umbod.infrastructure.persistence.runtime import (
        AppPersistenceRuntime,
        ConfiguredPersistenceRuntimeProvider,
    )
    from umbod.infrastructure.filesystem.migration import migrate_local_content
    from umbod.infrastructure.filesystem import (
        ContentConfig,
        InMemoryContentConfig,
        LocalContentConfig,
        S3ContentConfig,
        FilesystemConfig,
        create_access_control_driver,
        create_filesystem_namespaces,
        create_filesystem_namespace_management,
        create_namespace_group_access_patcher,
        create_filesystem_homes,
        create_filesystem_access,
        create_filesystem_browsing,
        create_filesystem_explorer,
        create_filesystem_sharing,
        create_filesystem_transactions,
        create_filesystem_creation,
        create_filesystem_uploads,
        create_content_driver,
        create_namespace_driver,
        create_filesystem,
    )

__all__ = [
    "FilesystemContentConfig",
    "InMemoryFilesystemContentConfig",
    "LocalFilesystemContentConfig",
    "S3FilesystemContentConfig",
    "OtlpReceiverConfig",
    "InMemoryConnectorStoreConfig",
    "PostgreSQLConnectorStoreConfig",
    "PostgreSQLOperatorFields",
    "ConnectorStoreConfig",
    "SQLiteConnectorStoreConfig",
    "TelemetryAnalyticsConfig",
    "validate_telemetry_analytics_sqlite_path",
    "OutboundHttpClientFactory",
    "OutboundHttpClientOptions",
    "create_http_log_adapters",
    "DownstreamMcpProxyClient",
    "create_proxy_prompt",
    "create_proxy_resource",
    "create_proxy_template",
    "create_proxy_tool",
    "DownstreamMcpConnections",
    "create_downstream_mcp_client_factory",
    "create_downstream_mcp_connections",
    "create_downstream_mcp_discovery",
    "create_downstream_mcp_probe",
    "SetupProviderFactory",
    "create_personal_connector_inventory",
    "create_personal_oauth_administration",
    "open_personal_refresh_service",
    "personal_callback_policy",
    "oauth_correlation",
    "create_personal_mcp_transport",
    "is_mcp_client_error",
    "open_anonymous_mcp_initialization",
    "open_official_mcp_registry",
    "DiscoveryAliases",
    "ServerCompatibility",
    "create_openai_events_compatibility",
    "create_routed_events_compatibility",
    "create_encrypted_file_key_value",
    "create_encrypted_webhook_store",
    "create_github_app_private_key_store",
    "open_github_skill_reader",
    "to_extension_skill",
    "create_mcp_metrics",
    "create_rest_metrics_recorder",
    "create_rest_metrics_http_server",
    "create_telemetry_app",
    "create_receiver_app_with_registry",
    "install_telemetry_receiver",
    "create_database_migrations",
    "migrate_local_content",
    "create_log_archive_backfill",
    "retry_telemetry_projection",
    "create_log_archive_replay",
    "create_log_archive_replay_with_normalizer",
    "create_configured_analytics_runtime",
    "create_disabled_analytics_runtime",
    "create_sqlite_analytics_runtime",
    "create_inmemory_key_value_driver",
    "create_request_cache",
    "AppPersistenceRuntime",
    "ConfiguredPersistenceRuntimeProvider",
    "ContentConfig",
    "InMemoryContentConfig",
    "LocalContentConfig",
    "S3ContentConfig",
    "FilesystemConfig",
    "create_access_control_driver",
    "create_filesystem_namespaces",
    "create_filesystem_namespace_management",
    "create_namespace_group_access_patcher",
    "create_filesystem_homes",
    "create_filesystem_access",
    "create_filesystem_browsing",
    "create_filesystem_explorer",
    "create_filesystem_sharing",
    "create_filesystem_transactions",
    "create_filesystem_creation",
    "create_filesystem_uploads",
    "create_content_driver",
    "create_namespace_driver",
    "create_filesystem",
    "SdkHttpBindingFactory",
    "create_bound_sdk_https_transport",
    "oauth_token_provider",
    "open_sdk_draft_validator",
    "create_installed_connector_input",
    "read_installed_sources",
    "read_project_sources",
    "open_sdk_tool_runtime",
]

_EXPORTS: dict[str, str] = {
    "FilesystemContentConfig": ".filesystem.content_settings",
    "InMemoryFilesystemContentConfig": ".filesystem.content_settings",
    "LocalFilesystemContentConfig": ".filesystem.content_settings",
    "S3FilesystemContentConfig": ".filesystem.content_settings",
    "OtlpReceiverConfig": ".metrics.collector.config",
    "InMemoryConnectorStoreConfig": ".persistence.settings",
    "PostgreSQLConnectorStoreConfig": ".persistence.postgresql.config",
    "PostgreSQLOperatorFields": ".persistence.postgresql.config",
    "ConnectorStoreConfig": ".persistence.settings",
    "SQLiteConnectorStoreConfig": ".persistence.settings",
    "TelemetryAnalyticsConfig": ".telemetry.sqlite.config",
    "validate_telemetry_analytics_sqlite_path": ".telemetry.sqlite.config",
    "create_encrypted_webhook_store": ".key_value",
    "create_inmemory_key_value_driver": ".key_value",
    "create_request_cache": ".key_value",
    "create_configured_analytics_runtime": ".telemetry",
    "create_disabled_analytics_runtime": ".telemetry",
    "create_sqlite_analytics_runtime": ".telemetry",
    "AppPersistenceRuntime": ".persistence.runtime",
    "ConfiguredPersistenceRuntimeProvider": ".persistence.runtime",
    "create_database_migrations": ".persistence.migration_composition",
    "migrate_local_content": ".filesystem.migration",
    "ContentConfig": ".filesystem",
    "InMemoryContentConfig": ".filesystem",
    "LocalContentConfig": ".filesystem",
    "S3ContentConfig": ".filesystem",
    "FilesystemConfig": ".filesystem",
    "create_access_control_driver": ".filesystem",
    "create_filesystem_namespaces": ".filesystem",
    "create_filesystem_namespace_management": ".filesystem",
    "create_namespace_group_access_patcher": ".filesystem",
    "create_filesystem_homes": ".filesystem",
    "create_filesystem_access": ".filesystem",
    "create_filesystem_browsing": ".filesystem",
    "create_filesystem_explorer": ".filesystem",
    "create_filesystem_sharing": ".filesystem",
    "create_filesystem_transactions": ".filesystem",
    "create_filesystem_creation": ".filesystem",
    "create_filesystem_uploads": ".filesystem",
    "create_content_driver": ".filesystem",
    "create_namespace_driver": ".filesystem",
    "create_filesystem": ".filesystem",
    "create_log_archive_backfill": ".telemetry.backfill_composition",
    "retry_telemetry_projection": ".telemetry.backfill_composition",
    "create_log_archive_replay": ".telemetry.replay_composition",
    "create_log_archive_replay_with_normalizer": ".telemetry.replay_composition",
    "OutboundHttpClientFactory": ".http",
    "OutboundHttpClientOptions": ".http",
    "create_http_log_adapters": ".http.logging",
    "DownstreamMcpProxyClient": ".mcp.client.proxy",
    "create_proxy_prompt": ".mcp.client.proxy",
    "create_proxy_resource": ".mcp.client.proxy",
    "create_proxy_template": ".mcp.client.proxy",
    "create_proxy_tool": ".mcp.client.proxy",
    "DownstreamMcpConnections": ".mcp.client.shared_composition",
    "create_downstream_mcp_client_factory": ".mcp.client.shared_composition",
    "create_downstream_mcp_connections": ".mcp.client.shared_composition",
    "create_downstream_mcp_discovery": ".mcp.client.shared_composition",
    "create_downstream_mcp_probe": ".mcp.client.shared_composition",
    "SetupProviderFactory": ".mcp.oauth.personal_composition",
    "create_personal_connector_inventory": ".mcp.oauth.personal_composition",
    "create_personal_oauth_administration": ".mcp.oauth.personal_composition",
    "open_personal_refresh_service": ".mcp.oauth.personal_composition",
    "personal_callback_policy": ".mcp.oauth.personal_composition",
    "oauth_correlation": ".mcp.oauth.personal_composition",
    "create_personal_mcp_transport": ".mcp.client.personal_composition",
    "is_mcp_client_error": ".mcp.client.client",
    "open_anonymous_mcp_initialization": ".mcp.endpoint_access",
    "open_official_mcp_registry": ".mcp.registry",
    "DiscoveryAliases": ".mcp.server.compatibility",
    "ServerCompatibility": ".mcp.server.compatibility",
    "create_openai_events_compatibility": ".mcp.server.compatibility",
    "create_routed_events_compatibility": ".mcp.server.compatibility",
    "create_encrypted_file_key_value": ".key_value.encrypted_file",
    "create_github_app_private_key_store": ".skills.github_app_secrets",
    "open_github_skill_reader": ".skills.composition",
    "to_extension_skill": ".skills.extension_format",
    "create_mcp_metrics": ".metrics.mcp.composition",
    "create_rest_metrics_recorder": ".metrics.rest.composition",
    "create_rest_metrics_http_server": ".metrics.rest.composition",
    "create_telemetry_app": ".metrics.collector.composition",
    "create_receiver_app_with_registry": ".metrics.collector.composition",
    "install_telemetry_receiver": ".metrics.collector.composition",
    "SdkHttpBindingFactory": ".sdk_connectors.authenticated_http",
    "create_bound_sdk_https_transport": ".sdk_connectors.https",
    "oauth_token_provider": ".sdk_connectors.oauth",
    "open_sdk_draft_validator": ".sdk_connectors",
    "create_installed_connector_input": ".sdk_connectors.installed_selection",
    "read_installed_sources": ".sdk_connectors.installed_sources",
    "read_project_sources": ".sdk_connectors.installed_sources",
    "open_sdk_tool_runtime": ".sdk_connectors.offline",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
