from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin
from umbod.core.connectors.portable.managed.readiness_ports import TargetSnapshot
from umbod.core.connectors.portable.managed.target_inventory import InventoryKind, InventoryRegistry
from umbod.core.connectors.portable.contracts import PortableManifest
from umbod.core.connectors.portable.ports import PortableExecutionError
from umbod.core.connectors.portable.targets import TargetBinding, TargetCall
from umbod.core.persistence import ReadSession


type Revalidate = Callable[[], Awaitable[bool]]


class ExecutionSnapshot(TargetSnapshot, Protocol):
    @property
    def pin(self) -> EffectivePortablePin: ...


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

        def checked(manifest: PortableManifest) -> TargetCall[Any, Any]:
            call = bind(manifest)
            if call.kind.kind_id != self.strategy.key.kind:
                raise PortableExecutionError("Mismatched portable target binding")
            return call

        return checked


@dataclass(frozen=True, slots=True)
class ExecutionTargets:
    inventory: InventoryRegistry
    entries: tuple[ExecutionTarget[Any], ...]

    def __post_init__(self) -> None:
        fields = {entry.approval_field for entry in self.entries}
        reserved = {"", "arguments", "portable_revision", "configuration_generation"}
        if not fields or len(fields) != len(self.entries) or fields & reserved:
            raise ValueError("Invalid target approval fields")
        if len(self.entries) != len(self.inventory.kinds) or {entry.key for entry in self.entries} != set(self.inventory.kinds):
            raise ValueError("Incomplete execution target registry")

    async def admit(
        self, session: ReadSession, connector_id: UUID, pin: EffectivePortablePin,
    ) -> tuple[AdmittedTarget[Any], ...]:
        admitted: list[AdmittedTarget[Any]] = []
        for strategy in self.entries:
            snapshot = await strategy.read(session, connector_id)
            if snapshot.pin != pin or not snapshot.ready:
                return ()
            admitted.append(AdmittedTarget(strategy, snapshot))
        return tuple(admitted)
