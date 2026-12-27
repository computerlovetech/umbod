from pydantic import JsonValue

from umbod.core.connectors.sdk.draft_validation.models import AbsentOutputSchema, ValidatedToolSnapshot
from umbod.core.connectors.sdk.managed.capabilities import ManagedCapabilities
from umbod.core.connectors.sdk.managed.http_inventory import HTTP_INVENTORY, ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.target_inventory import TargetInventory


def http_inventory(*targets: ManagedHttpTargetDeclaration) -> TargetInventory:
    return TargetInventory((HTTP_INVENTORY.group(targets, ""),))


def tool_capabilities(name: str, description: str, schema: dict[str, JsonValue]) -> ManagedCapabilities:
    tool = ValidatedToolSnapshot(
        operation_name=name, handler_id=f"tool:{name}", upload="", description=description,
        input_schema=schema, output_schema=AbsentOutputSchema(state="absent"),
    )
    return ManagedCapabilities(tools=(tool,), prompts=(), resources=(), connection_test="", connection_test_target="")
