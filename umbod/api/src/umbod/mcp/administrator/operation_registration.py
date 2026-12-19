from fastmcp.tools import FunctionTool

from umbod.mcp.connector_setup import ConnectorSetup
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .authorization import administrator_authorization_check
from .operation_facade import AdministratorOperationFacade
from .operations import APPLY, DISCOVER, INSPECT
from .setup_tools import AdminSetupTool, ConnectorAuthoringVisibility, inspection_description


def register_administrator_operation_tools(
    registrar: McpObservedToolRegistrar,
    facade: AdministratorOperationFacade,
    setup: ConnectorSetup,
    membership_claim: str,
    required_membership: str,
) -> ConnectorAuthoringVisibility:

    authorization = administrator_authorization_check(membership_claim, required_membership)
    registrar.register(
        facade.admin_discover,
        name=DISCOVER.tool,
        description=f"Discover administration targets. Set request.operation to one of: {DISCOVER.description()}",
        auth=authorization, builtin_response=True,
    )
    inspect = FunctionTool.from_function(
        facade.admin_inspect,
        name=INSPECT.tool,
        description=inspection_description(INSPECT),
        auth=authorization,
    )
    apply = FunctionTool.from_function(
        facade.admin_apply,
        name=APPLY.tool,
        description=(
            f"Apply one administration change. Set request.operation to one of: {APPLY.description()} "
            "If the outcome is uncertain, inspect current state before retrying."
        ),
        auth=authorization,
    )
    for admin in (inspect, apply):
        registrar.register_tool(
            AdminSetupTool(admin, setup), result_is_error=tool_result_is_error,
            operation_names=frozenset(), builtin_response=True,
        )
    return ConnectorAuthoringVisibility(setup.access, (inspect, apply))
