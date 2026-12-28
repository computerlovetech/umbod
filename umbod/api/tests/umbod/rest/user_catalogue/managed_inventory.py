from datetime import UTC, datetime

from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredToolWithoutOutputSchema, NoAuthConnectorDefinition, NoAuthCredentialState, ToolCatalogSnapshot, ToolIdentity,
)
from umbod.core.connectors.downstream_mcp.stores import (
    DownstreamMcpStores, ReplaceToolCatalog, SaveConnectorDefinition, SaveCredential,
)
from tests.support.sdk_revision_application import (
    BASELINE_SOURCE, RevisionApplyScenario, RevisionTestRuntime, mixed_revision, prepare_apply_scenario,
)
from umbod.core.activation import ActivationStatus, CapabilityRef, create_capability_activation_store
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database


async def publish_managed_inventory(database: Database, with_upload: bool) -> str:
    runtime = RevisionTestRuntime()
    manifest = mixed_revision(runtime.manifests[BASELINE_SOURCE])
    message = {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]}
    manifest = manifest.model_copy(update={"tools": tuple(
        tool.model_copy(update={"input_schema": message}) if tool.operation_name == "greet" else tool
        for tool in manifest.tools if with_upload or not tool.upload
    )})
    runtime.manifests[BASELINE_SOURCE] = manifest
    receipt, _, _ = await prepare_apply_scenario(RevisionApplyScenario(database, runtime))
    identity = sdk_permission_id(receipt.connector_id)
    activations = await create_capability_activation_store(database)
    await activations.set_status(CapabilityRef("sdk", identity, "prompt", "greet"), ActivationStatus.ENABLED)
    return identity


async def publish_colliding_tools(stores: DownstreamMcpStores, publish_alpha: bool) -> None:
    for identifier, prefix, key in (("alpha", "collision", "extra_echo"), ("beta", "collision_extra", "echo")):
        await stores.definitions.save(SaveConnectorDefinition(definition=NoAuthConnectorDefinition(
            connector_id=identifier, display_name=identifier, tool_name_prefix=prefix,
            endpoint_url=f"https://{identifier}.example/mcp",
        )))
        await stores.credentials.save(SaveCredential(credential=NoAuthCredentialState(connector_id=identifier)))
        await stores.catalogs.replace(ReplaceToolCatalog(snapshot=ToolCatalogSnapshot(
            connector_id=identifier, discovered_at=datetime.now(UTC), tools=(DiscoveredToolWithoutOutputSchema(
                identity=ToolIdentity(connector_id=identifier, downstream_name=key), title="Echo",
                description="Echo", input_schema={"type": "object"},
            ),),
        )))
        if identifier == "beta" or publish_alpha:
            await stores.publishing.publish_connector(identifier)
        await stores.activations.set_status(CapabilityRef("downstream_mcp", identifier, "tool", key), ActivationStatus.ENABLED)
