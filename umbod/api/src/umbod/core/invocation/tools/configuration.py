from typing import Protocol, Union

from messaging.ports import EventStream
from pydantic import ConfigDict, Field

from umbod.proxies import Model
from umbod.core.invocation.events import connector_invocation_policy_changed_event
from umbod.core.activation.events import connector_capability_activation_changed_event
from umbod.core.invocation.policy import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyRecord,
    ConnectorInvocationPolicyRevisionConflict,
    ConnectorKind,
    InvocationPolicyMode,
)
from umbod.core.invocation.tools.configuration_mutation import (
    ConnectorToolActivationChange,
    ConnectorToolConfigurationMutation,
    ConnectorToolConfigurationMutationPort,
    ConnectorToolConfigurationMutationResult,
    ConnectorToolInvocationPolicyChange,
)
from umbod.core.activation import ActivationStatus


class ActivationEventPublicationPolicy(Protocol):
    async def should_publish(self, connector_kind: ConnectorKind, connector_id: str) -> bool: ...


class AlwaysPublishActivationEvents:
    async def should_publish(self, connector_kind: ConnectorKind, connector_id: str) -> bool:
        del connector_kind, connector_id
        return True


class SuppressActivationEvents:
    async def should_publish(self, connector_kind: ConnectorKind, connector_id: str) -> bool:
        del connector_kind, connector_id
        return False


class SetConnectorToolActivation(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str = Field(min_length=1)
    activation_status: ActivationStatus


class SetConnectorToolInvocationPolicy(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str = Field(min_length=1)
    invocation_mode: InvocationPolicyMode
    expected_policy_revision: int = Field(ge=0)


class SetConnectorToolActivationAndInvocationPolicy(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_name: str = Field(min_length=1)
    activation_status: ActivationStatus
    invocation_mode: InvocationPolicyMode
    expected_policy_revision: int = Field(ge=0)


SetConnectorToolConfigurationItem = Union[
    SetConnectorToolActivation,
    SetConnectorToolInvocationPolicy,
    SetConnectorToolActivationAndInvocationPolicy,
]


class SetConnectorToolConfigurationCommand(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_kind: ConnectorKind
    connector_id: str = Field(min_length=1)
    items: tuple[SetConnectorToolConfigurationItem, ...] = Field(min_length=1)


class NoConnectorToolConfigurationEventStream:
    pass


def _activation_changes(
    items: tuple[SetConnectorToolConfigurationItem, ...],
) -> tuple[ConnectorToolActivationChange, ...]:
    activation_items = (
        item
        for item in items
        if isinstance(
            item, (SetConnectorToolActivation, SetConnectorToolActivationAndInvocationPolicy)
        )
    )
    return tuple(
        ConnectorToolActivationChange(
            operation_name=item.operation_name,
            status=item.activation_status,
        )
        for item in activation_items
    )


def _policy_changes(
    items: tuple[SetConnectorToolConfigurationItem, ...],
) -> tuple[ConnectorToolInvocationPolicyChange, ...]:
    policy_items = (
        item
        for item in items
        if isinstance(
            item,
            (SetConnectorToolInvocationPolicy, SetConnectorToolActivationAndInvocationPolicy),
        )
    )
    return tuple(
        ConnectorToolInvocationPolicyChange(
            operation_name=item.operation_name,
            mode=item.invocation_mode,
            expected_revision=item.expected_policy_revision,
        )
        for item in policy_items
    )


class SetConnectorToolConfiguration:
    def __init__(
        self,
        mutation_port: ConnectorToolConfigurationMutationPort,
        event_stream: EventStream | NoConnectorToolConfigurationEventStream,
        activation_event_publication: ActivationEventPublicationPolicy,
    ) -> None:
        self._mutation_port = mutation_port
        self._event_stream = event_stream
        self._activation_event_publication = activation_event_publication

    async def execute(
        self, command: SetConnectorToolConfigurationCommand
    ) -> ConnectorToolConfigurationMutationResult | ConnectorInvocationPolicyRevisionConflict:
        publish_activation_events = await self._activation_event_publication.should_publish(
            command.connector_kind, command.connector_id
        )
        result = await self._mutation_port.apply(self._mutation(command, publish_activation_events))
        if isinstance(result, ConnectorInvocationPolicyRevisionConflict):
            return result
        if result.events_persisted or isinstance(self._event_stream, NoConnectorToolConfigurationEventStream):
            return result
        await self._publish_activation_events(command, result)
        await self._publish_policy_events(command, result)
        return result

    async def _publish_activation_events(
        self,
        command: SetConnectorToolConfigurationCommand,
        result: ConnectorToolConfigurationMutationResult,
    ) -> None:
        if not await self._activation_event_publication.should_publish(
            command.connector_kind, command.connector_id
        ):
            return
        for changed in result.changed_activations:
            await self._event_stream.append(
                connector_capability_activation_changed_event(
                    command.connector_kind,
                    command.connector_id,
                    "tool",
                    changed.operation_name,
                )
            )

    async def _publish_policy_events(
        self,
        command: SetConnectorToolConfigurationCommand,
        result: ConnectorToolConfigurationMutationResult,
    ) -> None:
        for policy in result.policies:
            if policy.changed:
                record = ConnectorInvocationPolicyRecord(
                    key=ConnectorInvocationPolicyKey(
                        connector_kind=command.connector_kind,
                        connector_id=command.connector_id,
                        operation_name=policy.operation_name,
                    ),
                    mode=policy.mode,
                    revision=policy.revision,
                )
                await self._event_stream.append(connector_invocation_policy_changed_event(record))

    def _mutation(
        self, command: SetConnectorToolConfigurationCommand, publish_activation_events: bool
    ) -> ConnectorToolConfigurationMutation:
        return ConnectorToolConfigurationMutation(
            connector_kind=command.connector_kind,
            connector_id=command.connector_id,
            operation_names=tuple(dict.fromkeys(item.operation_name for item in command.items)),
            activation_changes=_activation_changes(command.items),
            policy_changes=_policy_changes(command.items),
            publish_activation_events=publish_activation_events,
        )


__all__ = [
    "ActivationEventPublicationPolicy",
    "AlwaysPublishActivationEvents",
    "NoConnectorToolConfigurationEventStream",
    "SetConnectorToolActivation",
    "SetConnectorToolActivationAndInvocationPolicy",
    "SetConnectorToolConfiguration",
    "SetConnectorToolConfigurationCommand",
    "SetConnectorToolConfigurationItem",
    "SetConnectorToolInvocationPolicy",
    "SuppressActivationEvents",
]
