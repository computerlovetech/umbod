from collections.abc import Callable
from contextlib import AsyncExitStack
from typing import Literal

import jwt
from starlette.applications import Starlette

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.tool_exposure import seed_provider_exposure
from tests.umbod.mcp.integration.managed_source import ManagedSource, deploy_source
from umbod.config import InMemoryConnectorStoreConfig
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation import ActivationStatus
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.context import PublicAppConfig, PublicAppRuntimeContext
from umbod.mcp.public_app import (
    build_starlette_app_with_shared_persistence,
    create_runtime_context,
)
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


_ECHO = '''from umbod_sdk.connectors import Connector

connector = Connector(
    id="echo", name="Echo", description="Returns messages to MCP clients.",
    capability_description="Echo deterministic messages.",
    configuration={"type": "object", "properties": {"workspace": {"type": "string"}},
                   "required": ["workspace"], "additionalProperties": False},
)

@connector.configuration_check
def check(configuration: dict) -> bool:
    return configuration["workspace"] == "Workspace"

@connector.tool(description="Return a message to the caller.", parameters={"message": "Message to return."})
def echo_message(message: str) -> dict:
    return {"message": message}

schema = {"type": "object", "properties": {"message": {"type": "string"}},
          "required": ["message"], "additionalProperties": False}

@connector.prompt(name="repeat_message", description="Repeat a message.", input_schema=schema)
def repeat_message(message: str) -> str:
    return "Repeat this message exactly: " + message

@connector.resource("echo://messages/{message}", name="echo_message", description="Read a message.", input_schema=schema)
def read_message(message: str) -> str:
    return "Echo resource: " + message
'''


async def build_public_app(
    runtime_resources: AsyncExitStack,
    exposure_mode: Literal["direct", "deferred", "codemode"]
    | Callable[[str], ProviderExposureMap] = "direct",
    *,
    tool_status: ActivationStatus = ActivationStatus.ENABLED,
) -> tuple[Starlette, str, PublicAppRuntimeContext, ManagedSource]:
    token = jwt.encode(
        {"email": "agent@example.com", "groups": ["agents"]}, key="", algorithm="none"
    )
    mode = exposure_mode if isinstance(exposure_mode, str) else "direct"
    settings = MCPAppSettings(
        filesystem={"preview_max_bytes": 37},
        rest={"metrics_enabled": False},
        mcp=MCPSettings(
            tool_exposure_default_mode="code_mode" if mode == "codemode" else mode,
            metrics_enabled=False,
            auth_mode="single_test_user",
            test_bearer_token=token,
            permission_group_claim="groups",
            downstream_discovery_enabled=False,
            _env_file=None,
        ),
        endpoints={"mcp_base_url": "http://localhost"},
        connector_store=InMemoryConnectorStoreConfig(),
        connector_security={
            "configuration_secret": "test-secret",
            "approval_state_key": "integration-approval-state-key-with-sufficient-entropy",
        },
        _env_file=None,
    )
    persistence_runtime = await prepared_inmemory_runtime()
    runtime_resources.push_async_callback(persistence_runtime.shutdown)
    database = persistence_runtime.database
    echo = await deploy_source(database, "echo", _ECHO, tool_status)
    if callable(exposure_mode):
        await seed_provider_exposure(database, exposure_mode(echo.identity))
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    permission_store = await create_group_permission_store(database)
    await permission_store.update_group_permissions(
        permission_grants(
            group_id="agents",
            connector_ids=(),
            capabilities=(
                ConnectorCapabilityRef(echo.identity, "tool", "echo_message"),
                ConnectorCapabilityRef(echo.identity, "prompt", "repeat_message"),
                ConnectorCapabilityRef(echo.identity, "resource_template", "echo://messages/{message}"),
            ),
        )
    )
    config = PublicAppConfig(
        settings=settings,
        telemetry=create_configured_mcp_telemetry(settings),
        api_base_url=None,
        persistence_runtime=persistence_runtime,
    )
    context = await create_runtime_context(
        config,
        downstream_client_factory=await create_configured_downstream_client_factory(
            config.settings, config.persistence_runtime.database, ciphers=ciphers
        ),
        ciphers=ciphers,
    )
    return (
        await build_starlette_app_with_shared_persistence(context),
        token,
        context,
        echo,
    )
