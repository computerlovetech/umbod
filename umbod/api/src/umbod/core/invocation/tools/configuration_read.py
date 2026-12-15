from collections.abc import Iterable
from typing import Protocol

from pydantic import ConfigDict, Field

from umbod.core.activation import ActivationStatus
from umbod.core.capabilities import CapabilityKind
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRecord,
    ConnectorKind,
    InvocationPolicyMode,
)
from umbod.proxies import Model


class ConnectorActivationReader(Protocol):
    async def get_connector_statuses(
        self, connector_kind: ConnectorKind, connector_id: str, capability_kind: CapabilityKind,
    ) -> dict[str, ActivationStatus]: ...


class ToolPolicyReader(Protocol):
    async def list(
        self, keys: tuple[ConnectorInvocationPolicyKey, ...],
    ) -> tuple[ConnectorInvocationPolicyRecord | None, ...]: ...


class ConnectorToolConfigurationSnapshot(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str
    activation_status: ActivationStatus
    invocation_mode: InvocationPolicyMode
    policy_revision: int = Field(ge=0)


async def read_tool_configuration_snapshots(
    connector_kind: ConnectorKind,
    connector_id: str,
    names: Iterable[str],
    activation_store: ConnectorActivationReader,
    policy_store: ToolPolicyReader,
) -> tuple[ConnectorToolConfigurationSnapshot, ...]:
    selected = tuple(names)
    if not selected:
        return ()
    statuses = await activation_store.get_connector_statuses(connector_kind, connector_id, "tool")
    keys = tuple(
        ConnectorInvocationPolicyKey(connector_kind, connector_id, name)
        for name in selected
    )
    policies = await policy_store.list(keys)
    return tuple(
        ConnectorToolConfigurationSnapshot(
            operation_name=name,
            activation_status=statuses.get(name, ActivationStatus.DISABLED),
            invocation_mode=policy.mode if policy is not None else "direct",
            policy_revision=policy.revision if policy is not None else 0,
        )
        for name, policy in zip(selected, policies, strict=True)
    )
