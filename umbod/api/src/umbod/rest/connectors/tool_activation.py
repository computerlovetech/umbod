from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from messaging.ports import EventStream

from umbod.core.activation import ActivationListFilter, ActivationPort
from umbod.core.invocation import (
    ConnectorInvocationPolicyRevisionConflict,
    ConnectorInvocationPolicyStore,
    ConnectorKind,
)
from umbod.core.invocation.tools.configuration import (
    ActivationEventPublicationPolicy,
    SetConnectorToolConfiguration,
    SetConnectorToolConfigurationCommand,
)
from umbod.core.invocation.tools.configuration_mutation import (
    ConnectorToolConfigurationMutationPort,
)
from umbod.core.invocation.tools.configuration_read import read_tool_configuration_snapshots
from umbod.rest.connectors.invocation_policy import invocation_policy_conflict_response
from umbod.rest.connectors.schemas import (
    ToolActivationBatchRequestItem,
    ToolActivationBatchResponse,
    ToolActivationBatchResponseItem,
)


@dataclass(frozen=True)
class ListedActivationNames:
    pass


@dataclass(frozen=True)
class CatalogOperationNames:
    names: frozenset[str]


def default_unknown_tool_error(operation_name: str) -> HTTPException:
    return HTTPException(status_code=404, detail="Connector tool was not found")


async def list_tool_activations(
    *,
    connector_kind: ConnectorKind,
    connector_id: str,
    activation_port: ActivationPort,
    policy_store: ConnectorInvocationPolicyStore,
    operation_names: ListedActivationNames | CatalogOperationNames,
    activation_filter: ActivationListFilter,
) -> ToolActivationBatchResponse:
    tools = await activation_port.list_activations(
        connector_id,
        "tool",
        activation_filter,
    )
    selected = (
        (tool.ref.capability_key, tool.activation_status)
        for tool in tools
        if isinstance(operation_names, ListedActivationNames) or tool.ref.capability_key in operation_names.names
    )
    snapshots = await read_tool_configuration_snapshots(connector_kind, connector_id, selected, policy_store)
    return ToolActivationBatchResponse(
        connector_id=connector_id,
        tools=[
            ToolActivationBatchResponseItem(
                tool_id=snapshot.operation_name,
                activation_status=snapshot.activation_status.value,
                invocation_mode=snapshot.invocation_mode,
                policy_revision=snapshot.policy_revision,
            )
            for snapshot in snapshots
        ],
    )


async def put_tool_activations(
    *,
    connector_kind: ConnectorKind,
    connector_id: str,
    items: Sequence[ToolActivationBatchRequestItem],
    known_operation_names: Collection[str],
    mutation_port: ConnectorToolConfigurationMutationPort,
    event_stream: EventStream,
    activation_event_policy: ActivationEventPublicationPolicy,
    unknown_tool_error: Callable[[str], HTTPException],
) -> ToolActivationBatchResponse | JSONResponse:
    for item in items:
        if item.tool_id not in known_operation_names:
            raise unknown_tool_error(item.tool_id)
    try:
        mutation_result = await SetConnectorToolConfiguration(
            mutation_port,
            event_stream,
            activation_event_policy,
        ).execute(
            SetConnectorToolConfigurationCommand.model_validate(
                {
                    "connector_kind": connector_kind,
                    "connector_id": connector_id,
                    "items": [
                        {
                            "operation_name": item.tool_id,
                            **item.model_dump(exclude_none=True, exclude={"tool_id"}),
                        }
                        for item in items
                    ],
                }
            )
        )
    except ConnectorInvocationPolicyRevisionConflict as error:
        return invocation_policy_conflict_response(error)
    return ToolActivationBatchResponse(
        connector_id=connector_id,
        tools=[
            ToolActivationBatchResponseItem(
                tool_id=snapshot.operation_name,
                activation_status=snapshot.activation_status.value,
                invocation_mode=snapshot.invocation_mode,
                policy_revision=snapshot.policy_revision,
            )
            for snapshot in mutation_result.snapshots
        ],
    )
