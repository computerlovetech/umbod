from dataclasses import dataclass
from functools import partial
from secrets import token_urlsafe
from time import time

from fastmcp import FastMCP
from fastmcp.server.middleware import AuthMiddleware
from fastmcp.server.providers import LocalProvider
from pydantic import TypeAdapter

from umbod.config import AppConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.filesystem.content.grants import DownloadGrants
from umbod.core.filesystem.events.service import FilesystemEventProvider
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.invocation import DatabaseApprovalNonceStore
from umbod.core.persistence import Database
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.infrastructure import ContentConfig, create_content_driver
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth
from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpToolRegistry

from .caller import PublicFilesystemCallers, configure_filesystem_identity
from .deletion.approval import McpFilesystemDeletionApproval
from .discovery.authorization import FilesystemToolVisibility, FilesystemVisibilityMiddleware
from .factory import DatabaseFilesystemServiceFactory
from .ports import FilesystemGroupClaimFields
from .registration import register_filesystem_tools
from .resources import register_filesystem_resources


@dataclass(frozen=True)
class FilesystemMcpApp:
    provider: LocalProvider
    visibility: FilesystemToolVisibility
    event_provider: FilesystemEventProvider

    def mount(self, server: FastMCP) -> None:
        McpToolRegistry(server).mount(self.provider)
        position = next(
            (index for index, layer in enumerate(server.middleware) if isinstance(layer, AuthMiddleware)),
            len(server.middleware),
        )
        server.middleware.insert(position, FilesystemVisibilityMiddleware(self.visibility))


def create_filesystem_mcp_app(
    settings: AppConfig, database: Database, server: FastMCP, claim_fields: FilesystemGroupClaimFields,
    publisher: McpInvocationPublisher, application_failures: SignalPublisher[ApplicationFailure],
    *, registry: GrantTargetRegistry,
) -> FilesystemMcpApp:
    filesystem = settings.filesystem
    content = create_content_driver(TypeAdapter(ContentConfig).validate_python(filesystem.content.model_dump()))
    policy = create_system_settings_service_with_defaults(
        database, defaults=ConfiguredSystemSettingsDefaults(settings),
    )
    callers, resolver = configure_filesystem_identity(settings, server, claim_fields, registry=registry)
    issuer = filesystem_managed_issuer(settings)
    if isinstance(server.auth, PublicManagedMultiAuth):
        callers = PublicFilesystemCallers(server, server.auth, issuer, callers, database)
    visibility = FilesystemToolVisibility(callers, policy, resolver)
    provider, registrar = McpToolRegistry.new_observed_provider(publisher)
    services = DatabaseFilesystemServiceFactory(
        database, content, filesystem.upload_max_bytes,
        issuer, settings.endpoints.api_base_url,
        filesystem.preview_max_bytes, site_base_url=settings.endpoints.site_base_url, resolver=resolver,
        registry=registry,
        download_issuer=DownloadGrants.production(filesystem.download_secret),
    )
    register_filesystem_tools(
        registrar, callers, services, visibility,
        McpFilesystemDeletionApproval(
            nonce_store=DatabaseApprovalNonceStore(database),
            clock=time, random_token=partial(token_urlsafe, 24),
            policy=policy,
        ),
    )
    template = register_filesystem_resources(provider, callers, services, application_failures)
    visibility.register_template(template)
    return FilesystemMcpApp(provider, visibility, FilesystemEventProvider(resolver))
