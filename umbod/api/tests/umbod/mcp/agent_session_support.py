from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx2
from cryptography.fernet import Fernet
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import SecretStr
from starlette.applications import Starlette

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.umbod.mcp.integration.managed_source import ManagedSource, deploy_source
from umbod.core.activation import ActivationStatus
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService,
    CreateAgent,
    create_agent_credential_service,
    create_agent_credential_verifier,
)
from umbod.core.permissions.domain import (
    ConnectorCapabilityRef,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.persistence import Database
from umbod.mcp.auth.agent_tokens import create_public_agent_auth
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.public_app import build_mcp
from umbod.mcp.signals import McpToolInvocationCompleted, McpToolInvocationFailed, McpToolInvocationFailureCategory
from umbod.mcp.settings import (
    MCPAppSettings,
    MCPSettings,
    OIDCOAuthStorageSettings,
    OIDCSettings,
)

AGENT_GROUP = "agent-operators"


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
    permissions: GroupPermissionStore
    credentials: AgentCredentialService
    agent_id: str
    token: SecretStr
    invocations: list[str]
    authorization_denials: list[str]
    database: Database
    connector: ManagedSource

    def mcp_client(self) -> Client:
        return Client(transport(self.app, self.token))

    def http_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url="http://localhost"
        )


async def grant_permissions(
    permissions: GroupPermissionStore, ref: ConnectorCapabilityRef
) -> None:
    await permissions.update_group_permissions(
        permission_grants(AGENT_GROUP, (), (ref,))
    )


def transport(app: Starlette, token: SecretStr) -> StreamableHttpTransport:
    def create_client(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **options)

    return StreamableHttpTransport(
        "http://localhost/mcp",
        headers={"Authorization": f"Bearer {token.get_secret_value()}"},
        httpx_client_factory=create_client,
    )


@asynccontextmanager
async def agent_application(path: Path, mode: ExposureMode) -> AsyncIterator[AgentApplication]:
    runtime = await prepared_inmemory_runtime()
    try:
        permissions = await create_group_permission_store(runtime.database)
        connector = await deploy_source(runtime.database, "slack", _CHANNEL, ActivationStatus.ENABLED)
        await grant_permissions(permissions, ConnectorCapabilityRef(connector.identity, "tool", "read"))
        credentials = create_agent_credential_service(
            runtime.database, AdministratorAccess("administrators")
        )
        issued = await credentials.create(
            AGENT_ADMIN,
            CreateAgent(
                display_name="Automation",
                group_id=AGENT_GROUP,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            ),
        )
        settings = MCPAppSettings(
            mcp=MCPSettings(
                auth_mode="oidc",
                tool_exposure_default_mode="code_mode" if mode == "codemode" else mode,
            ),
            oidc=OIDCSettings(
                provider="google",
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
        composite = create_public_agent_auth(
            oauth, create_agent_credential_verifier(runtime.database)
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

        server = await build_mcp(
            settings, composite, runtime, InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",)),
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
            yield AgentApplication(
                app,
                permissions,
                credentials,
                issued.metadata.agent_id,
                issued.token,
                invocations,
                authorization_denials,
                runtime.database,
                connector,
            )
    finally:
        await runtime.shutdown()
