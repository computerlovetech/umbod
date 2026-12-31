from datetime import UTC, datetime

from tests.umbod.mcp.agent_session_support import AgentApplication
from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredPrompt, DiscoveredResource, DiscoveredResourceTemplate, DiscoveredToolWithoutOutputSchema,
    NoAuthConnectorDefinition, NoAuthCredentialState, PromptArgument, ToolCatalogSnapshot, ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import (
    ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential, create_downstream_mcp_stores,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef

WEATHER_TOOL = ConnectorCapabilityRef("weather", "tool", "forecast")
WEATHER_PROMPT = ConnectorCapabilityRef("weather", "prompt", "weather_prompt")
WEATHER_RESOURCE = ConnectorCapabilityRef("weather", "resource", "data://weather/weather")
WEATHER_TEMPLATE = ConnectorCapabilityRef("weather", "resource_template", "data://weather/{city}")


async def publish_weather(session: AgentApplication) -> None:
    stores = await create_downstream_mcp_stores(
        session.ciphers.downstream_mcp, session.database,
        oauth_application_encryption_available=session.ciphers.oauth_application_encryption_available,
    )
    await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
        connector_id="weather", display_name="weather", endpoint_url="https://weather.example/mcp",
    )))
    await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id="weather")))
    await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
        connector_id="weather", discovered_at=datetime.now(UTC),
        tools=(DiscoveredToolWithoutOutputSchema(
            identity=ToolIdentity(connector_id="weather", downstream_name="forecast"),
            title="Forecast", description="City forecast", input_schema={
                "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"],
            },
        ),),
        prompts=(DiscoveredPrompt(
            name="weather_prompt", title="Weather", description="Weather prompt",
            arguments=(PromptArgument(name="city", required=True),),
        ),),
        resources=(DiscoveredResource(
            name="weather", title="Weather", description="Weather", uri=WEATHER_RESOURCE.capability_key,
        ),),
        resource_templates=(DiscoveredResourceTemplate(
            name="city", title="City", description="City", uri_template=WEATHER_TEMPLATE.capability_key,
        ),),
    )))
    await stores.publishing.publish_connector("weather")
    for ref in (WEATHER_TOOL, WEATHER_PROMPT, WEATHER_RESOURCE, WEATHER_TEMPLATE):
        await stores.activations.set_status(CapabilityRef(
            connector_kind="downstream_mcp", connector_id=ref.connector_id,
            capability_kind=ref.capability_kind, capability_key=ref.capability_key,
        ), ActivationStatus.ENABLED)
    await session.server.downstream_mcp_discovery_runtime.reconcile()
