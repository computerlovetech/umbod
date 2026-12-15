from dataclasses import dataclass
from enum import Enum
from typing import Literal, Protocol

from umbod.core.capabilities.domain import CapabilityKind


ActivationConnectorKind = Literal["native", "downstream_mcp", "portable"]


class ActivationStatus(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


@dataclass(frozen=True)
class CapabilityRef:
    connector_kind: ActivationConnectorKind
    connector_id: str
    capability_kind: CapabilityKind
    capability_key: str


@dataclass(frozen=True)
class CapabilityActivationState:
    ref: CapabilityRef
    activation_status: ActivationStatus


class CapabilityActivationReader(Protocol):
    async def get_status(self, ref: CapabilityRef) -> ActivationStatus: ...

class ActivationStore(CapabilityActivationReader, Protocol):
    async def get_connector_statuses(
        self, connector_kind: ActivationConnectorKind, connector_id: str, capability_kind: CapabilityKind,
    ) -> dict[str, ActivationStatus]: ...

    async def set_status(self, ref: CapabilityRef, status: ActivationStatus) -> None: ...

    async def set_statuses(self, states: tuple[CapabilityActivationState, ...]) -> None: ...

    async def reconcile(
        self,
        connector_kind: ActivationConnectorKind,
        connector_id: str,
        capability_kind: CapabilityKind,
        current_keys: tuple[str, ...],
    ) -> None: ...
