from umbod.core.administrator.connectors.inventory import downstream_authorization_mode
from umbod.core.capabilities.descriptions import (
    ConnectorCapabilityDescriptionKey,
    ConnectorCapabilityDescriptionOverrideStore,
    OverriddenCapabilityDescription,
)
from umbod.core.connectors.downstream_mcp.management import (
    DownstreamConnectorInventoryItem,
    DownstreamConnectorQueries,
)
from umbod.core.connectors.downstream_mcp.models import (
    ConnectorDefinition,
    ConnectorUnhealthy,
    StaticBearerConnectorDefinition,
)
from umbod.core.connectors.downstream_mcp.stores import ConnectorHealthFound

from .schemas import (
    CapabilityDescriptionOverrideResponse,
    ConnectorConfigurationResponse,
    ConnectorHealthResponse,
    ConnectorResponse,
    ConnectorSummaryResponse,
    OverriddenCapabilityDescriptionOverrideResponse,
    SystemCapabilityDescriptionOverrideResponse,
)


async def connector_response(
    queries: DownstreamConnectorQueries,
    definition: ConnectorDefinition,
    public_mcp_base_url: str,
    override_store: ConnectorCapabilityDescriptionOverrideStore,
) -> ConnectorResponse:
    key = ConnectorCapabilityDescriptionKey(
        kind="downstream_mcp", connector_id=definition.connector_id
    )
    override = await override_store.get(key)
    if isinstance(override, OverriddenCapabilityDescription):
        effective_description = override.description
        override_response: CapabilityDescriptionOverrideResponse = (
            OverriddenCapabilityDescriptionOverrideResponse(
                description=override.description,
                revision=override.revision,
            )
        )
    else:
        effective_description = definition.capability_description
        override_response = SystemCapabilityDescriptionOverrideResponse(revision=override.revision)
    summary = summary_response(await queries.inventory_item(definition))
    connection = configuration_response(definition, await queries.credential_configured(definition))
    return ConnectorResponse(
        **summary.model_dump(),
        **connection.model_dump(exclude={"auth_mode", "authorization_mode"}),
        tool_name_prefix=definition.tool_name_prefix,
        capability_description=effective_description,
        base_capability_description=definition.capability_description,
        effective_capability_description=effective_description,
        capability_description_override=override_response,
        public_path=definition.public_path,
        public_url=f"{public_mcp_base_url}{definition.public_path}",
    )


def configuration_response(definition: ConnectorDefinition, configured: bool) -> ConnectorConfigurationResponse:
    return ConnectorConfigurationResponse(
        endpoint_url=definition.endpoint_url,
        auth_mode=definition.auth_type,
        authorization_mode=downstream_authorization_mode(definition),
        header_type=(
            definition.header_type
            if isinstance(definition, StaticBearerConnectorDefinition)
            else "bearer"
        ),
        custom_header_name=(
            definition.custom_header_name
            if isinstance(definition, StaticBearerConnectorDefinition)
            else None
        ),
        credential_configured=configured,
    )


def summary_response(item: DownstreamConnectorInventoryItem) -> ConnectorSummaryResponse:
    definition = item.definition
    health_result = item.health
    if isinstance(health_result, ConnectorHealthFound):
        health = health_result.health
        health_response = ConnectorHealthResponse(
            status=health.status,
            checked_at=health.checked_at,
            reason=health.reason if isinstance(health, ConnectorUnhealthy) else None,
        )
    else:
        health_response = ConnectorHealthResponse(status="unknown")
    return ConnectorSummaryResponse(
        connector_id=definition.connector_id,
        display_name=definition.display_name,
        icon_url=item.icon_url,
        auth_mode=definition.auth_type,
        authorization_mode=downstream_authorization_mode(definition),
        publication_status="published" if item.published else "unpublished",
        health=health_response,
    )
