from typing import Annotated, Literal
from unittest.mock import AsyncMock, Mock

import pytest
from mcp.types import InputRequiredResult
from pydantic import Field, TypeAdapter, ValidationError

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.operations import APPLY, DISCOVER, INSPECT
from umbod.mcp.administrator.registry import Interaction, OperationRegistry, change, inspect
from umbod.mcp.administrator.services import AdministratorServices


class CountGrants(OperationInput):
    operation: Literal["count_grants"]
    group_id: str


async def count_grants(services: AdministratorServices, principal: AdministratorPrincipal, request: CountGrants) -> Annotated[int, Field(ge=0)]:
    permissions = await services.inspection.read_group_permissions(principal, request.group_id)
    return len(permissions.connector_ids)


async def invalid_confirmation(
    _services: AdministratorServices, _principal: AdministratorPrincipal, _request: CountGrants,
) -> tuple[int, InputRequiredResult]:
    raise AssertionError("Invalid handler must not run")


class ReservedRequest(OperationInput):
    operation: Literal["read_setup"]


async def reserved_request(
    _services: AdministratorServices, _principal: AdministratorPrincipal, _request: ReservedRequest,
) -> str:
    return "reserved"


class ConfirmRevision(OperationInput):
    operation: Literal["confirm_revision"]


async def confirm_revision(
    _services: AdministratorServices, _principal: AdministratorPrincipal, _request: ConfirmRevision,
) -> int | InputRequiredResult:
    return 1


@pytest.mark.asyncio
async def test_new_operation_supplies_both_schemas_guidance_and_execution_without_dispatch_changes() -> None:
    entry = inspect(count_grants, "Count connector grants.")
    registry = OperationRegistry("admin_inspect", (*INSPECT.entries.values(), entry))
    adapter = TypeAdapter(registry.request_type)
    assert "count_grants" in adapter.json_schema()["discriminator"]["mapping"]
    assert "count_grants: Count connector grants." in registry.description()
    with pytest.raises(ValidationError):
        adapter.validate_python({"operation": "count_grants"})
    request = adapter.validate_python({"operation": "count_grants", "group_id": "ops"})
    principal = AdministratorPrincipal(memberships=("admin",))
    services = Mock(spec=AdministratorServices)
    services.inspection.read_group_permissions = AsyncMock(return_value=GroupPermissionSet("ops", ("a", "b"), ()))
    result = await registry.dispatch(services, principal, request)
    services.inspection.read_group_permissions.assert_awaited_once_with(principal, "ops")
    assert result.model_dump() == {"operation": "count_grants", "result": 2}
    assert TypeAdapter(registry.response_type).validate_json(result.model_dump_json()) == result
    assert entry.response.model_json_schema()["properties"]["result"]["minimum"] == 0
    with pytest.raises(ValidationError):
        entry.response(operation="count_grants", result=-1)
    assert "count_grants" not in INSPECT.entries
    with pytest.raises(KeyError):
        await APPLY.dispatch(services, principal, request)


def test_registry_rejects_duplicate_tags_and_unguided_writes() -> None:
    entry = inspect(count_grants, "Count grants.")
    with pytest.raises(ValueError, match="Reserved"):
        OperationRegistry("admin_inspect", (inspect(reserved_request, "Read setup."),))
    with pytest.raises(TypeError, match="guidance"):
        inspect(count_grants, "")
    with pytest.raises(ValueError, match="Duplicate"):
        OperationRegistry("admin_inspect", (entry, entry))
    with pytest.raises(ValueError, match="recovery"):
        change(count_grants, "Change grants.", interaction=Interaction.REVERSIBLE, recovery="")


def test_confirmed_changes_require_continuations_and_are_direct_only() -> None:
    with pytest.raises(TypeError, match="continuation"):
        change(count_grants, "Change grants.", interaction=Interaction.CONFIRM, recovery="Inspect.")
    with pytest.raises(TypeError, match="continuation"):
        change(invalid_confirmation, "Confirm grants.", interaction=Interaction.CONFIRM, recovery="Inspect.")
    with pytest.raises(TypeError, match="elicitation"):
        change(confirm_revision, "Change grants.", interaction=Interaction.REVERSIBLE, recovery="Inspect.")
    entry = change(confirm_revision, "Confirm revision.", interaction=Interaction.CONFIRM, recovery="Inspect.")
    registry = OperationRegistry("admin_apply", (*APPLY.entries.values(), entry), **APPLY.variants)
    assert {op.name for op in registry.direct_only} == {"delete_group", "delete_connector", "delete_namespace", "delete_skill_source", "update_connector_configuration", "update_provider_group_mappings", "confirm_revision"}
    assert registry.resolve({"operation": "update_provider_group_mappings", "change": {}}) not in registry.direct_only
    assert registry.resolve({"operation": "update_provider_group_mappings", "reset": {}}) in registry.direct_only
    assert registry.resolve({"operation": "update_connector_configuration", "desired_state": {}}) not in registry.direct_only
    assert registry.resolve({"operation": "update_connector_configuration", "delete_portable_target_binding": {}}) in registry.direct_only
    assert "InputRequiredResult" not in repr(TypeAdapter(registry.response_type).json_schema())
    assert not DISCOVER.direct_only and not INSPECT.direct_only
