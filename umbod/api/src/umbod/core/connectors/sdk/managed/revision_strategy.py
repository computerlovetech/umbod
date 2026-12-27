from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from umbod.core.persistence import DatabaseSession, ReadSession

from .pinned_source import PinnedTargets
from .revision_inspection import CheckedRevisionPair
from .target_inventory import TargetInventory


@dataclass(frozen=True, slots=True)
class RevisionRequest:
    connector_id: UUID
    candidate_revision_id: UUID
    expected_active_revision_id: UUID
    review_id: str = ""


@dataclass(frozen=True, slots=True)
class RevisionContext:
    pair: CheckedRevisionPair
    targets: TargetInventory
    connector_id: UUID
    configuration_generation: UUID
    publication_revision: int


@dataclass(frozen=True, slots=True)
class NoRevisionDependencies:
    pass


@dataclass(frozen=True, slots=True)
class InvalidReplacements:
    pass


class TargetRevisionUnavailable(Exception):
    pass


class TargetRevisionWrite(Protocol):
    async def replace(self, session: DatabaseSession) -> None: ...

    async def emit_provider_changes(self, session: DatabaseSession) -> None: ...


@dataclass(frozen=True, slots=True)
class TargetRevisionPlan[Command, Review]:
    review_id: str
    review: Review | NoRevisionDependencies
    prepare: Callable[[Command], TargetRevisionWrite | InvalidReplacements] = field(repr=False)


class TargetRevisionEvidence[Command, Review](Protocol):
    def matches(self, targets: TargetInventory) -> bool: ...

    def plan(self, context: RevisionContext) -> TargetRevisionPlan[Command, Review]: ...


class TargetRevisionStrategy[Command, Review](Protocol):
    async def read(
        self, session: ReadSession, connector_id: UUID, scope: PinnedTargets,
    ) -> TargetRevisionEvidence[Command, Review]: ...
