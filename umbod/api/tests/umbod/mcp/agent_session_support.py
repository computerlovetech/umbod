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
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from tests.support.connector_permissions import permission_grants
from tests.support.connector_plugins import SlackAdminConfiguration
from tests.umbod.mcp.connectors.native.tools.tool_support import (
    ConnectorToolMapping,
    InMemoryConnectorPublishingStore,
)
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialService,
    CreateAgent,
    create_agent_credential_service,
    create_agent_credential_verifier,
)
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.permissions.domain import (
    ConnectorCapabilityRef,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.ports import GroupPermissionStore
from umbod.core.persistence import Database
from umbod.mcp.auth.agent_tokens import create_public_agent_auth
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.auth.transport import AuthenticatedMcpTransport
from umbod.mcp.http_transport import MAX_MCP_REQUEST_BODY_BYTES, create_mcp_http_app
from umbod.mcp.public_app import build_mcp_with_adapters
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.settings import (
    MCPAppSettings,
    MCPSettings,
    OIDCOAuthStorageSettings,
    OIDCSettings,
)
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry

AGENT_GROUP = "agent-operators"


ALLOWED_TOOL = ConnectorCapabilityRef("slack", "tool", "read")


DENIED_TOOL = ConnectorCapabilityRef("slack", "tool", "write")


AGENT_ADMIN = AdministratorPrincipal(memberships=("administrators",))


ExposureMode = Literal["direct", "deferred", "codemode"]


@dataclass(frozen=True)
class AgentSession:
    client: Client
    http: httpx2.AsyncClient
    permissions: GroupPermissionStore
    credentials: AgentCredentialService
    agent_id: str
    token: SecretStr
    invocations: list[str]
    database: Database


async def grant_permissions(
    permissions: GroupPermissionStore, ref: ConnectorCapabilityRef
) -> None:
    await permissions.update_group_permissions(
        permission_grants(AGENT_GROUP, ("slack",), (ref,))
    )


async def connector_runtime(invocations: list[str]) -> ConnectorRuntime:
    def read() -> dict[str, bool]:
        invocations.append("read")
        return {"ok": True}

    def write() -> dict[str, bool]:
        invocations.append("write")
        return {"ok": True}

    configuration = InMemoryConnectorCurrentConfigurationStore()
    await configuration.save_current_configuration(
        "slack",
        SlackAdminConfiguration(
            workspace_name="Workspace",
            bot_token=SecretStr("test"),
            default_channel_id="C-AGENTS",
        ),
    )
    publishing = InMemoryConnectorPublishingStore()
    await publishing.publish_connector("slack")
    return ConnectorRuntime(
        connector_registrations=[
            {
                "id": "slack",
                "display_name": "Slack",
                "capability_description": "Channel operations",
                "configuration_schema": SlackAdminConfiguration,
            }
        ],
        connector_configuration_store=configuration,
        connector_publishing_store=publishing,
        connector_tool_mappings=[
            ConnectorToolMapping("slack", "read", "Channel read operation", read),
            ConnectorToolMapping("slack", "write", "Channel write operation", write),
        ],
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
async def agent_session(path: Path, mode: ExposureMode) -> AsyncIterator[AgentSession]:
    runtime = await prepared_inmemory_runtime()
    try:
        permissions = await create_group_permission_store(runtime.database)
        await grant_permissions(permissions, ALLOWED_TOOL)
        activations = await create_capability_activation_store(runtime.database)
        for ref in (ALLOWED_TOOL, DENIED_TOOL):
            await activations.set_status(
                CapabilityRef(
                    "native", ref.connector_id, ref.capability_kind, ref.capability_key
                ),
                ActivationStatus.ENABLED,
            )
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
        ciphers = ConnectorCiphers.from_settings(settings.connector_security)
        server = await build_mcp_with_adapters(
            settings,
            AuthenticatedMcpTransport(composite),
            await connector_runtime(invocations),
            (),
            runtime,
            telemetry=create_configured_mcp_telemetry(settings),
            downstream_client_factory=await create_configured_downstream_client_factory(
                settings, runtime.database, ciphers=ciphers
            ),
            ciphers=ciphers,
        )

        @server.tool(meta={"connector_id": "slack", "operation_name": "read"})
        def unrelated_extension() -> str:
            invocations.append("extension")
            return "not allowed"

        app = create_mcp_http_app(
            server, path="/mcp", max_request_body_bytes=MAX_MCP_REQUEST_BODY_BYTES
        )
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
            ) as http,
            Client(transport(app, issued.token)) as client,
        ):
            yield AgentSession(
                client,
                http,
                permissions,
                credentials,
                issued.metadata.agent_id,
                issued.token,
                invocations,
                runtime.database,
            )
    finally:
        await runtime.shutdown()
