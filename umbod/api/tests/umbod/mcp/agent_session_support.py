from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx2
from cryptography.fernet import Fernet
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.auth import AuthProvider
from pydantic import SecretStr
from starlette.applications import Starlette

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import patch_group_permissions, register_group_with_grants
from umbod.core.groups import GroupInstance
from tests.support.tool_exposure import seed_provider_exposure
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import InMemoryServerClientFactory
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.tool_exposure import ProviderExposure
from tests.umbod.mcp.integration.managed_source import ManagedSource, deploy_source
from umbod.core.activation import ActivationStatus
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.connectors.downstream_mcp.catalog import StoreBackedDownstreamCapabilityCatalog
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.group_grants.models import AgentGrantTarget, GrantTarget
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.permissions.composition import compose_connector_permission_catalog
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.agent_tokens import (
    UpdateAgent,
    AgentCredentialService,
    CreateAgent,
    create_agent_credential_service,
)
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore, read_ask_policy_keys
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch
from umbod.core.persistence import Database
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.auth.transport import AuthenticatedMcpTransport
from umbod.mcp.public_app import build_mcp_with_adapters
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.signals import McpToolInvocationCompleted, McpToolInvocationFailed, McpToolInvocationFailureCategory
from umbod.mcp.settings import (
    MCPAppSettings,
    MCPSettings,
    OIDCOAuthStorageSettings,
    OIDCSettings,
    RuntimeSettings,
)

AGENT_GROUP = "agent-operators"
AGENT_ISSUER = "https://accounts.google.com"


_CHANNEL = '''from umbod_sdk.connectors import Connector

connector = Connector(
    id="slack", name="Slack", description="Channel operations.", capability_description="Read and write channels.",
    configuration={"type": "object", "properties": {"workspace": {"type": "string"}},
                   "required": ["workspace"], "additionalProperties": False},
)

@connector.configuration_check
def check(configuration: dict) -> bool:
    return configuration["workspace"] == "Workspace"

@connector.tool(description="Channel read operation.")
def read() -> dict:
    return {"ok": True}

@connector.tool(description="Channel write operation.")
def write() -> dict:
    return {"ok": True}
'''


AGENT_ADMIN = AdministratorPrincipal(memberships=("administrators",))


ExposureMode = Literal["direct", "deferred", "codemode"]


@dataclass(frozen=True)
class AgentApplication:
    app: Starlette
    group: GroupInstance
    credentials: AgentCredentialService
    agent_id: str
    token: SecretStr
    invocations: list[str]
    authorization_denials: list[str]
    database: Database
    connector: ManagedSource
    server: FastMCP
    ciphers: ConnectorCiphers
    downstream: InMemoryServerClientFactory

    async def set_ask(self, key: ConnectorInvocationPolicyKey) -> None:
        result = await DatabaseConnectorInvocationPolicyStore(self.database).compare_and_set_batch((
            ConnectorInvocationPolicyUpdate(key, "ask", 0),
        ))
        assert isinstance(result, tuple)

    async def refresh_policies(self) -> None:
        self.server.caller_snapshot_middleware.replace_ask_policies(await read_ask_policy_keys(self.database))

    async def set_exposure(self, policy: ProviderExposure) -> None:
        policies = {f"connector:{self.connector.identity}": policy}
        await seed_provider_exposure(self.database, policies)
        self.server.tool_exposure_runtime.replace_exposure(policies)

    async def set_direct(self, revision: int, *refs: ConnectorCapabilityRef) -> None:
        target = AgentGrantTarget(kind="agent", agent_id=self.agent_id)
        await self.set_grants(DEFAULT_TARGET_REGISTRY, target, revision, *refs)

    async def set_grants(
        self, registry: GrantTargetRegistry, target: GrantTarget, revision: int, *refs: ConnectorCapabilityRef,
    ) -> None:
        stores = await create_downstream_mcp_stores(
            self.ciphers.downstream_mcp, self.database,
            oauth_application_encryption_available=self.ciphers.oauth_application_encryption_available,
        )
        catalog = compose_connector_permission_catalog(
            StoreBackedDownstreamCapabilityCatalog(stores.definitions, stores.catalogs),
            stores.definitions, stores.publishing, stores.activations, DatabaseManagedConnectorCatalogStore(self.database),
        )
        service = ConnectorGrantManagementService(
            self.database, AdministratorAccess("administrators"), catalog, registry=registry,
        )
        await service.replace(AGENT_ADMIN, target, revision, refs)

    async def remove_memberships(self) -> None:
        await self.credentials.update(AGENT_ADMIN, UpdateAgent(
            agent_id=self.agent_id, display_name="Unbound", memberships=(), expected_revision=1,
        ))

    def mcp_client(self) -> Client:
        return Client(transport(self.app, self.token))

    def http_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url="http://localhost"
        )


async def grant_permissions(
    database: Database, group: GroupInstance, ref: ConnectorCapabilityRef,
) -> None:
    await patch_group_permissions(database, group, ConnectorPermissionPatch(
        connectors=(), capabilities=(CapabilityPermissionUpdate(ref, "enabled"),),
    ))


def transport(app: Starlette, token: SecretStr) -> StreamableHttpTransport:
    def create_client(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **options)

    return StreamableHttpTransport(
        "http://localhost/mcp",
        headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        httpx_client_factory=create_client,
    )


@asynccontextmanager
async def agent_application(
    path: Path, mode: ExposureMode, **servers: FastMCP,
) -> AsyncIterator[AgentApplication]:
    async with managed_application(path, mode, lambda oauth, db: create_public_managed_auth(oauth, db, DEFAULT_IDENTITIES), **servers) as session:
        yield session


@asynccontextmanager
async def managed_application(
    path: Path, mode: ExposureMode,
    auth_factory: Callable[[AuthProvider, Database], PublicManagedMultiAuth],
    /,
    **servers: FastMCP,
) -> AsyncIterator[AgentApplication]:
    runtime = await prepared_inmemory_runtime()
    try:
        connector = await deploy_source(runtime.database, "slack", _CHANNEL, ActivationStatus.ENABLED)
        membership = await register_group_with_grants(
            runtime.database, AGENT_GROUP, (), (ConnectorCapabilityRef(connector.identity, "tool", "read"),),
        )
        credentials = create_agent_credential_service(
            runtime.database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY
        )
        issued = await credentials.create(
            AGENT_ADMIN,
            CreateAgent(
                display_name="Automation",
                memberships=(membership,),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            ),
        )
        settings = MCPAppSettings(
            runtime=RuntimeSettings(auth="oidc"),
            mcp=MCPSettings(
                auth_mode="oidc",
                tool_exposure_default_mode="code_mode" if mode == "codemode" else mode,
            ),
            oidc=OIDCSettings(
                provider="google",
                issuer_url=AGENT_ISSUER,
                client_id="oauth-client",
                client_secret="oauth-secret",
                required_scopes=["read"],
            ),
            oauth_storage=OIDCOAuthStorageSettings(
                directory=str(path / "oauth"),
                encryption_key=Fernet.generate_key().decode(),
            ),
        )
        oauth = MCPAuthProviderFactory().create(settings)
        assert oauth is not None
        composite = auth_factory(
            oauth, runtime.database
        )
        invocations: list[str] = []
        authorization_denials: list[str] = []

        def record_invocation(event: McpToolInvocationCompleted) -> None:
            tool = event.started.tool
            if tool.connector_id == connector.identity and tool.operation_name is not None:
                if isinstance(event, McpToolInvocationFailed) and event.failure_category == McpToolInvocationFailureCategory.AUTHORIZATION:
                    authorization_denials.append(tool.operation_name)
                else:
                    invocations.append(tool.operation_name)

        downstream = InMemoryServerClientFactory(servers)
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        server = await build_mcp_with_adapters(
            settings, AuthenticatedMcpTransport(composite), runtime,
            InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",)),
            ciphers=ciphers, telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=downstream,
            registry=composite.registry,
        )
        server.invocation_signals.invocation_completed.connect("test.agent_dispatch", record_invocation)
        await server.managed_sdk_provider.reconcile()

        @server.tool(meta={"connector_id": connector.identity, "operation_name": "read"})
        def unrelated_extension() -> str:
            invocations.append("extension")
            return "not allowed"

        app = create_mcp_http_app(
            server, path="/mcp", max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES
        )
        async with app.router.lifespan_context(app):
            session = AgentApplication(
                app,
                membership,
                credentials,
                issued.metadata.agent_id,
                issued.token,
                invocations,
                authorization_denials,
                runtime.database,
                connector,
                server,
                ciphers,
                downstream,
            )
            await session.refresh_policies()
            yield session
    finally:
        await runtime.shutdown()
