import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Optional

from fastmcp import Client, FastMCP
from fastmcp.tools import ToolResult
from mcp.types import Icon, TextContent, ToolAnnotations

from tests.persistence_runtime import create_inmemory_runtime
from tests.support import InMemoryMcpMetricsRecorder
from tests.support.application_failures import CapturingApplicationFailures
from tests.umbod.infrastructure.mcp_client.client_fakes import wrap_proxy_client
from tests.umbod.mcp.connectors.downstream_mcp.discovery_operation_support import (
    CapturedCapabilityPermissions,
    personal_discovery_with_policy,
    personal_policies,
)
from tests.umbod.mcp.connectors.downstream_mcp.signal_support import invocation_signals
from umbod.core.activation import (
    ActivationStatus,
    ActivationStore,
    CapabilityRef,
    create_capability_activation_store,
)
from umbod.core.capabilities.descriptions import (
    SystemConnectorCapabilityDescriptionOverrideStore,
)
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt,
    DiscoveredResource,
    DiscoveredResourceTemplate,
    DiscoveredToolWithOutputSchema,
    NoAuthConnectorDefinition,
    NoAuthCredentialState,
    PromptArgument,
    ToolCatalogSnapshot,
    ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.personal.tools import (
    DisabledPersonalToolRuntime,
    PersonalToolRuntime,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoverDownstreamTools
from umbod.core.connectors.downstream_mcp.stores import (
    CONNECTOR_CREDENTIAL_TABLE,
    CONNECTOR_DEFINITION_TABLE,
    TOOL_CATALOG_TABLE,
    ConnectorDefinitionStoreService,
    EncryptedCredentialStoreService,
    ReplaceToolCatalog,
    SaveConnectorDefinition,
    SaveCredential,
    ToolCatalogStoreService,
)
from umbod.core.diagnostics import ApplicationFailure
from umbod.core.invocation import (
    ConnectorInvocation,
    ConnectorInvocationPolicy,
    PermitAllConnectorInvocationPolicy,
)
from umbod.core.persistence import Database
from umbod.core.publishing.stores.schema import PUBLICATION_STATE_TABLE
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.signals import SignalPublisher
from umbod.infrastructure import DownstreamMcpProxyClient
from umbod.mcp.connectors.downstream_mcp import (
    ConnectorAwareDownstreamMcpToolProvider,
    DownstreamToolPermissionPolicySource,
    UnrestrictedDownstreamToolPermissionPolicy,
)
from umbod.mcp.connectors.downstream_mcp.runtime import (
    DownstreamDiscoveryStores,
    create_downstream_discovery_runtime,
)
from umbod.mcp.metrics import McpMetricsRecorder
from umbod.mcp.signals import McpSignals, SignalToolExecutionPipelineFactory


class RecordingInvocationPolicy:
    def __init__(self, events: list[str], failure: BaseException | None = None) -> None:
        self.events = events
        self.failure = failure
        self.invocations: list[ConnectorInvocation] = []

    async def evaluate(self, invocation: ConnectorInvocation) -> None:
        self.events.append("policy")
        self.invocations.append(invocation)
        if self.failure is not None:
            raise self.failure


@dataclass(frozen=True)
class ProviderOptions:
    display_names: dict[str, str] | None
    signals: McpSignals | None


class InMemoryServerClientFactory:
    def __init__(self, servers: dict[str, FastMCP]) -> None:
        self._servers = servers
        self.created: list[str] = []

    def create(self, command: DiscoverDownstreamTools) -> DownstreamMcpProxyClient:
        connector_id = command.definition.connector_id
        self.created.append(connector_id)
        return wrap_proxy_client(Client(self._servers[connector_id]))


async def build_provider(
    servers: dict[str, FastMCP],
    options: ProviderOptions = ProviderOptions(None, None),
    invocation_policy: ConnectorInvocationPolicy = PermitAllConnectorInvocationPolicy(),
    *,
    metrics_recorder: Optional[McpMetricsRecorder] = None,
    personal_runtime: Optional[PersonalToolRuntime] = None,
    reserved_tool_names: frozenset[str] = frozenset(),
) -> tuple[
    ConnectorAwareDownstreamMcpToolProvider,
    InMemoryServerClientFactory,
    ConnectorPublishingStoreService,
    ActivationStore,
    ToolCatalogStoreService,
]:
    return await provider_with_dependencies(
        servers,
        options,
        invocation_policy,
        metrics_recorder or InMemoryMcpMetricsRecorder(),
        personal_runtime or DisabledPersonalToolRuntime(),
        create_inmemory_runtime().database,
        UnrestrictedDownstreamToolPermissionPolicy(),
        reserved_tool_names=reserved_tool_names,
    )


async def provider_with_dependencies(
    servers: dict[str, FastMCP],
    options: ProviderOptions,
    invocation_policy: ConnectorInvocationPolicy,
    metrics_recorder: McpMetricsRecorder,
    personal_runtime: PersonalToolRuntime,
    database: Database,
    permission_policy: DownstreamToolPermissionPolicySource,
    *,
    application_failures: SignalPublisher[ApplicationFailure] | None = None,
    reserved_tool_names: frozenset[str] = frozenset(),
) -> tuple[
    ConnectorAwareDownstreamMcpToolProvider,
    InMemoryServerClientFactory,
    ConnectorPublishingStoreService,
    ActivationStore,
    ToolCatalogStoreService,
]:
    definitions = ConnectorDefinitionStoreService(database, CONNECTOR_DEFINITION_TABLE)
    credentials = EncryptedCredentialStoreService(
        database, CONNECTOR_CREDENTIAL_TABLE, AuthenticatedTextCipher("test-key")
    )
    catalogs = ToolCatalogStoreService(database, TOOL_CATALOG_TABLE)
    publishing = ConnectorPublishingStoreService(database, PUBLICATION_STATE_TABLE)
    activations = await create_capability_activation_store(database)
    factory = InMemoryServerClientFactory(servers)
    for connector_id in servers:
        await definitions.save(
            SaveConnectorDefinition(
                definition=NoAuthConnectorDefinition(
                    connector_id=connector_id,
                    display_name=(options.display_names or {}).get(
                        connector_id, connector_id
                    ),
                    capability_description=f"Manage {connector_id} forecasts",
                    endpoint_url=f"https://{connector_id}.example/mcp",
                )
            )
        )
        await credentials.save(
            SaveCredential(credential=NoAuthCredentialState(connector_id=connector_id))
        )
        await catalogs.replace(
            ReplaceToolCatalog(
                snapshot=ToolCatalogSnapshot(
                    connector_id=connector_id,
                    discovered_at=datetime(2026, 1, 1, tzinfo=UTC),
                    prompts=(
                        DiscoveredPrompt(
                            name="weather_prompt",
                            title="Weather prompt",
                            description="Build a weather prompt",
                            arguments=(PromptArgument(name="city", required=True),),
                        ),
                    ),
                    resources=(
                        DiscoveredResource(
                            name="weather",
                            title="Weather",
                            uri=f"data://{connector_id}/weather",
                            description="Current weather",
                        ),
                    ),
                    resource_templates=(
                        DiscoveredResourceTemplate(
                            name="weather_city",
                            title="Weather city",
                            uri_template=f"data://{connector_id}/{{city}}",
                            description="Weather by city",
                        ),
                    ),
                    tools=(
                        DiscoveredToolWithOutputSchema(
                            identity=ToolIdentity(
                                connector_id=connector_id, downstream_name="forecast"
                            ),
                            title="Forecast",
                            description="Detailed forecast",
                            input_schema={
                                "type": "object",
                                "properties": {"city": {"type": "string"}},
                                "required": ["city"],
                            },
                            output_schema={"type": "object"},
                            annotations={"readOnlyHint": True},
                            icons=(
                                {
                                    "src": "https://example.test/icon.png",
                                    "mimeType": "image/png",
                                },
                            ),
                            meta={"vendor": "weather"},
                            execution={"taskSupport": "optional"},
                        ),
                    ),
                )
            )
        )
        await publishing.publish_connector(connector_id)
        await activations.set_status(
            CapabilityRef(
                connector_kind="downstream_mcp",
                connector_id=connector_id,
                capability_kind="tool",
                capability_key="forecast",
            ),
            ActivationStatus.ENABLED,
        )
        await activations.set_status(
            CapabilityRef(
                connector_kind="downstream_mcp",
                connector_id=connector_id,
                capability_kind="prompt",
                capability_key="weather_prompt",
            ),
            ActivationStatus.ENABLED,
        )
        await activations.set_status(
            CapabilityRef(
                connector_kind="downstream_mcp",
                connector_id=connector_id,
                capability_kind="resource",
                capability_key=f"data://{connector_id}/weather",
            ),
            ActivationStatus.ENABLED,
        )
        await activations.set_status(
            CapabilityRef(
                connector_kind="downstream_mcp",
                connector_id=connector_id,
                capability_kind="resource_template",
                capability_key=f"data://{connector_id}/{{city}}",
            ),
            ActivationStatus.ENABLED,
        )
    signals = options.signals or invocation_signals(metrics_recorder)
    discovery_runtime = create_downstream_discovery_runtime(
        DownstreamDiscoveryStores(
            personal_policies=personal_policies(database),
            definitions=definitions,
            credentials=credentials,
            catalogs=catalogs,
            publishing=publishing,
            activations=activations,
            descriptions=SystemConnectorCapabilityDescriptionOverrideStore(),
        ),
        application_failures
        if application_failures is not None
        else CapturingApplicationFailures(),
    )
    await discovery_runtime.reconcile()
    return (
        ConnectorAwareDownstreamMcpToolProvider(
            discovery_runtime=discovery_runtime,
            personal_discovery=personal_discovery_with_policy(
                discovery_runtime, permission_policy
            ),
            personal_runtime=personal_runtime,
            definitions=definitions,
            credentials=credentials,
            catalogs=catalogs,
            publishing=publishing,
            activations=activations,
            client_factory=factory,
            execution_permissions=CapturedCapabilityPermissions(permission_policy),
            connector_scope="",
            signals=signals,
            execution_pipelines=SignalToolExecutionPipelineFactory(
                signals, invocation_policy
            ),
            reserved_tool_names=reserved_tool_names,
        ),
        factory,
        publishing,
        activations,
        catalogs,
    )


def downstream_server(
    calls: list[str] | None = None, *, is_error: bool = False
) -> FastMCP:
    server = FastMCP("downstream")

    @server.tool(
        name="forecast",
        annotations=ToolAnnotations(readOnlyHint=True),
        icons=[Icon(src="https://example.test/icon.png", mimeType="image/png")],
    )
    async def forecast(city: str) -> ToolResult:
        if calls is not None:
            calls.append(city)
        await asyncio.sleep(0)
        return ToolResult(
            content=[TextContent(type="text", text=city, annotations=None, _meta=None)],
            structured_content={"city": city},
            meta={"response": "unchanged"},
            is_error=is_error,
        )

    @server.resource("data://weather/weather")
    def weather_resource() -> str:
        return "weather"

    @server.resource("data://weather/{city}")
    def weather_city(city: str) -> str:
        return city

    @server.prompt(name="weather_prompt")
    def weather_prompt(city: str) -> str:
        return city

    return server
