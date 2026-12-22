from typing import Literal

from pydantic import ConfigDict, Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.identity_directory import GroupPage, ObservedGroupSearch
from umbod.core.responses import RetryAdvice
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappingsChange,
)
from umbod.mcp.administrator.operation_inputs import OperationInput
from umbod.mcp.administrator.registry import Interaction, change, discover, inspect
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.elicitation.protocol import ConfirmationCall
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected


class SearchObservedGroups(ObservedGroupSearch):
    model_config = ConfigDict(strict=True)

    operation: Literal["search_observed_groups"] = Field(
        description="Find observed external group values for the configured issuer and permission claim."
    )


class ReadProviderGroupMappings(OperationInput):
    operation: Literal["read_provider_group_mappings"] = Field(
        description="Read the effective mapping source, ordered pairs and revision for updates."
    )


class UpdateProviderGroupMappings(OperationInput):
    operation: Literal["update_provider_group_mappings"] = Field(
        description="Change ordinary access mappings without changing groups, grants or administrator membership."
    )
    change: ProviderGroupMappingsChange = Field(
        description="Set replaces every pair; edit removes and adds exact pairs. Use the revision from read_provider_group_mappings."
    )


async def search(
    services: AdministratorServices, principal: AdministratorPrincipal, request: SearchObservedGroups,
) -> GroupPage:
    return await services.provider_group_mappings.search(principal, request)


async def read(
    services: AdministratorServices, principal: AdministratorPrincipal, _request: ReadProviderGroupMappings,
) -> EffectiveProviderGroupMappings:
    return await services.provider_group_mappings.read(principal)


async def update(
    services: AdministratorServices, principal: AdministratorPrincipal, request: UpdateProviderGroupMappings,
) -> EffectiveProviderGroupMappings:
    if ConfirmationCall.current().is_continuation():
        operation_rejected_before_work()
        raise operation_rejected(
            "provider_group_mappings_reset_approval_denied", "A mapping change cannot resume a reset.", RetryAdvice.NEVER,
        )
    return await services.provider_group_mappings.change(principal, request.change)


_RECOVERY = "Call admin_inspect with read_provider_group_mappings and review the current pairs and revision before retrying."

OPERATIONS = (
    discover(
        search,
        "Search observed provider values by case-insensitive substring. Observations are incomplete suggestions, "
        "not required for mapping. Use list_groups for registered Umbod group IDs.",
    ),
    inspect(
        read,
        "The built_in_default has no mappings. An admin_override can also be empty. "
        "Use the returned revision as expected_revision for update_provider_group_mappings.",
    ),
    change(
        update,
        "Use change.operation edit to remove existing pairs or add new ones, or set to replace all mappings, "
        "losing omitted pairs. Even an empty list stores an override. Use nonblank external_value and registered "
        "group_id from list_groups. Preserve case and whitespace. Do not duplicate pairs. "
        "Only ordinary access changes, not administrator membership. "
        "Use expected_revision from read_provider_group_mappings and inspect again before retrying.",
        interaction=Interaction.REVERSIBLE, recovery=_RECOVERY,
    ),
)
