from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from umbod.core.connectors.sdk.managed.pinned_source import EffectiveSdkPin
from umbod.core.connectors.sdk.managed.readiness_ports import TargetSnapshot
from umbod.core.connectors.sdk.managed.target_inventory import InventoryKind, InventoryRegistry
from umbod.core.connectors.sdk.contracts import SdkManifest
from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.targets import TargetBinding, TargetCall
from umbod.core.persistence import ReadSession


type Revalidate = Callable[[], Awaitable[bool]]


class ExecutionSnapshot(TargetSnapshot, Protocol):
    @property
    def pin(self) -> EffectiveSdkPin: ...


@dataclass(frozen=True, slots=True)
class ExecutionTarget[Snapshot: ExecutionSnapshot]:
    key: InventoryKind[Any]
    approval_field: str
    read: Callable[[ReadSession, UUID], Awaitable[Snapshot]]
    bind: Callable[[UUID, Snapshot, Revalidate], TargetBinding]


@dataclass(frozen=True, slots=True)
class AdmittedTarget[Snapshot: ExecutionSnapshot]:
    strategy: ExecutionTarget[Snapshot]
    snapshot: Snapshot = field(repr=False)

    @property
    def versions(self) -> dict[str, str]:
        return {name: str(binding.version) for name, binding in self.snapshot.configured.items()}

    def binding(self, connector_id: UUID, revalidate: Revalidate) -> TargetBinding:
        bind = self.strategy.bind(connector_id, self.snapshot, revalidate)

        def checked(manifest: SdkManifest) -> TargetCall[Any, Any]:
            call = bind(manifest)
            if call.kind.kind_id != self.strategy.key.kind:
                raise SdkExecutionError("Mismatched SDK target binding")
            return call

        return checked


@dataclass(frozen=True, slots=True)
class ExecutionTargets:
    inventory: InventoryRegistry
    entries: tuple[ExecutionTarget[Any], ...]

    def __post_init__(self) -> None:
        fields = {entry.approval_field for entry in self.entries}
        reserved = {
            "", "arguments", "sdk_revision", "configuration_generation", "publication_revision", "activation_stamp", "grant_ids",
        }
        if not fields or len(fields) != len(self.entries) or fields & reserved:
            raise ValueError("Invalid target approval fields")
        if len(self.entries) != len(self.inventory.kinds) or {entry.key for entry in self.entries} != set(self.inventory.kinds):
            raise ValueError("Incomplete execution target registry")

    async def admit(
        self, session: ReadSession, connector_id: UUID, pin: EffectiveSdkPin,
    ) -> tuple[AdmittedTarget[Any], ...]:
        admitted: list[AdmittedTarget[Any]] = []
        for strategy in self.entries:
            snapshot = await strategy.read(session, connector_id)
            if snapshot.pin != pin or not snapshot.ready:
                return ()
            admitted.append(AdmittedTarget(strategy, snapshot))
        return tuple(admitted)
