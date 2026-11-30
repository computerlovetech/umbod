from collections.abc import Iterable

from umbod.core.activation import ActivationStatus
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyStore,
    ConnectorKind,
)
from umbod.core.invocation.tools.configuration_mutation import ConnectorToolConfigurationSnapshot


async def read_tool_configuration_snapshots(
    connector_kind: ConnectorKind,
    connector_id: str,
    activations: Iterable[tuple[str, ActivationStatus]],
    policy_store: ConnectorInvocationPolicyStore,
) -> tuple[ConnectorToolConfigurationSnapshot, ...]:
    selected = tuple(activations)
    keys = tuple(
        ConnectorInvocationPolicyKey(connector_kind, connector_id, name)
        for name, _ in selected
    )
    policies = await policy_store.list(keys)
    return tuple(
        ConnectorToolConfigurationSnapshot(
            operation_name=name,
            activation_status=status,
            invocation_mode=policy.mode if policy is not None else "direct",
            policy_revision=policy.revision if policy is not None else 0,
        )
        for (name, status), policy in zip(selected, policies, strict=True)
    )
