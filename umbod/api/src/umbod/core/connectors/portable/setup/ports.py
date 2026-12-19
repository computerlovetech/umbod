from typing import Protocol
from uuid import UUID

from umbod.core.persistence import DatabaseSession, ReadSession

from ..managed.readiness_ports import TargetSnapshot
from ..managed.schema import ManagedTargetKey


class SetupBindings[Snapshot: TargetSnapshot, Credential, Declaration](Protocol):
    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> Snapshot: ...

    async def save_in_session(
        self, session: DatabaseSession, target: ManagedTargetKey, authentication: Credential, declaration: Declaration,
    ) -> UUID: ...


class IdentifiedTarget(Protocol):
    @property
    def target_id(self) -> str: ...


class ProposedTarget(IdentifiedTarget, Protocol):
    @property
    def action(self) -> str: ...


class PendingBinding(ProposedTarget, Protocol):
    @property
    def generation(self) -> str: ...


class BindingUnavailable(Exception):
    pass
