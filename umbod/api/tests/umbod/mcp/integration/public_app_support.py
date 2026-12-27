from contextlib import AsyncExitStack
from typing import Literal, Optional

import jwt
from pydantic import ConfigDict, Field, SecretStr
from starlette.applications import Starlette
from umbod_sdk.connectors.plugin_api import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.proxies import Model

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.connector_permissions import permission_grants
from tests.support.tool_exposure import seed_provider_exposure
from umbod.config import InMemoryConnectorStoreConfig
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.core.activation import (
    ActivationStatus,
    CapabilityRef,
    create_capability_activation_store,
)
from umbod.core.configuration import (
    ConnectorConfigurationRegistry,
    ConnectorConfigurationService,
)
from umbod.core.configuration.persistence.factories import (
    create_encrypted_connector_configuration_store,
)
from umbod.core.connectors.native.deployment.availability import (
    DeploymentConnectorAvailability,
)
from umbod.core.connectors.native.runtime import assemble_connector_runtime
from umbod.core.permissions.domain import (
    ConnectorCapabilityRef,
)
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.tool_exposure import ProviderExposureMap
from umbod.mcp.context import PublicAppConfig, PublicAppRuntimeContext
from umbod.mcp.public_app import (
    build_starlette_app_with_shared_persistence,
    create_runtime_context,
)
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


class EchoConfiguration(Model):
    model_config = ConfigDict(extra="forbid")
    api_token: SecretStr = Field(description="Token used by the echo connector.")


def echo_connector() -> Connector:
    connector = Connector(
        id="echo",
        name="Echo",
        description="Returns messages to MCP clients.",
        capability_description="Echo deterministic messages.",
        configuration=EchoConfiguration,
    )

    @connector.configuration_check
    def check_configuration(
        configuration: EchoConfiguration,
    ) -> ConfigurationCheckResult:
        return ConfigurationCheckResult.valid()

    @connector.tool(description="Return a message to the caller.")
    def echo_message(
        message: str = Field(description="Message to return."),
        configuration: Optional[EchoConfiguration] = None,
    ) -> dict[str, str]:
        return {"message": message}

    @connector.prompt(
        description="Create a prompt that asks an agent to repeat a message."
    )
    def repeat_message(
        message: str = Field(description="Message for the agent to repeat."),
        configuration: Optional[EchoConfiguration] = None,
    ) -> str:
        return f"Repeat this message exactly: {message}"

    @connector.resource(
        "echo://messages/{message}",
        name="echo_message",
        description="Read a deterministic echo message.",
    )
    def read_message(
        message: str = Field(description="Message to read."),
        configuration: Optional[EchoConfiguration] = None,
    ) -> str:
        return f"Echo resource: {message}"

    return connector


async def build_public_app(
    runtime_resources: AsyncExitStack,
    exposure_mode: Literal["direct", "deferred", "codemode"]
    | ProviderExposureMap = "direct",
    *,
    tool_status: ActivationStatus = ActivationStatus.ENABLED,
) -> tuple[Starlette, str, PublicAppRuntimeContext, ConnectorPublishingStoreService]:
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
    persistence_runtime = create_inmemory_runtime()
    runtime_resources.push_async_callback(persistence_runtime.shutdown)
    await persistence_runtime.readiness.ensure_ready()
    if isinstance(exposure_mode, dict):
        await seed_provider_exposure(persistence_runtime.database, exposure_mode)
    ciphers = ConnectorCiphers.from_settings(settings.connector_security)
    configuration_store = ConnectorConfigurationService(
        registry=ConnectorConfigurationRegistry(schemas={"echo": EchoConfiguration}),
        store=await create_encrypted_connector_configuration_store(
            persistence_runtime.database
        ),
        cipher=ciphers.configuration,
    )
    publishing_store = ConnectorPublishingStoreService(
        persistence_runtime.database, PUBLICATION_STATE_TABLE
    )
    await configuration_store.save_current_configuration(
        "echo", EchoConfiguration(api_token=SecretStr("valid-token"))
    )
    await publishing_store.publish_connector("echo")
    connector_runtime = assemble_connector_runtime(
        plugins=[echo_connector()],
        availability=DeploymentConnectorAvailability.from_mapping(
            {"connectors": [{"id": "echo"}]}
        ),
        configuration_store=configuration_store,
        publishing_store=publishing_store,
    )
    activation_store = await create_capability_activation_store(
        persistence_runtime.database
    )
    await activation_store.set_status(
        CapabilityRef("native", "echo", "tool", "echo_message"), tool_status
    )
    permission_store = await create_group_permission_store(persistence_runtime.database)
    await permission_store.update_group_permissions(
        permission_grants(
            group_id="agents",
            connector_ids=("echo",),
            capabilities=(
                ConnectorCapabilityRef("echo", "tool", "echo_message"),
                ConnectorCapabilityRef("echo", "prompt", "repeat_message"),
                ConnectorCapabilityRef(
                    "echo", "resource_template", "echo://messages/{message}"
                ),
            ),
        )
    )
    await activation_store.set_status(
        CapabilityRef("native", "echo", "prompt", "repeat_message"),
        ActivationStatus.ENABLED,
    )
    await activation_store.set_status(
        CapabilityRef(
            "native", "echo", "resource_template", "echo://messages/{message}"
        ),
        ActivationStatus.ENABLED,
    )
    config = PublicAppConfig(
        settings=settings,
        telemetry=create_configured_mcp_telemetry(settings),
        connector_runtime=connector_runtime,
        source_stores=ConnectorRuntimeSourceStores(),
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
        publishing_store,
    )
