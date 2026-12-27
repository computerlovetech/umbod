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
