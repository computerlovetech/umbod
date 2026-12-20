from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from json import dumps
from typing import Any
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.persistence import DatabaseSession, ReadSession

from .pinned_source import PinnedTargets
from .revision_strategy import (
    InvalidReplacements, NoRevisionDependencies, RevisionContext, TargetRevisionEvidence,
    TargetRevisionPlan, TargetRevisionStrategy, TargetRevisionUnavailable, TargetRevisionWrite,
)
from .target_inventory import InventoryKind, InventoryRegistry, TargetInventory


@dataclass(frozen=True, slots=True)
class RevisionTargetStrategy[Command, Part]:
    key: InventoryKind[Any]
    strategy: TargetRevisionStrategy[Command, Part]


@dataclass(frozen=True, slots=True)
class _Writes:
    changes: tuple[TargetRevisionWrite, ...]

    async def replace(self, session: DatabaseSession) -> None:
        for change in self.changes:
            await change.replace(session)

    async def emit_provider_changes(self, session: DatabaseSession) -> None:
        for change in self.changes:
            await change.emit_provider_changes(session)


@dataclass(frozen=True, slots=True)
class _Evidence[Command, Part, Review]:
    entries: tuple[tuple[TargetKindId, TargetRevisionEvidence[Command, Part]], ...]
    baseline_kinds: frozenset[TargetKindId]
    render: Callable[[str, tuple[Part, ...]], Review]

    def matches(self, targets: TargetInventory) -> bool:
        return all(evidence.matches(targets) for _, evidence in self.entries)

    def plan(self, context: RevisionContext) -> TargetRevisionPlan[Command, Review]:
        plans = tuple((kind, evidence.plan(context)) for kind, evidence in self.entries)
        required = self.baseline_kinds.union(ref.kind for ref in context.targets.references)
        identifiers: list[tuple[TargetKindId, str]] = []
        parts: list[Part] = []
        for kind, plan in plans:
            if isinstance(plan.review, NoRevisionDependencies):
                if plan.review_id:
                    raise TargetRevisionUnavailable()
                continue
            if not plan.review_id:
                raise TargetRevisionUnavailable()
            identifiers.append((kind, plan.review_id))
            parts.append(plan.review)
        if not required.issubset(kind for kind, _ in identifiers):
            raise TargetRevisionUnavailable()
        review_id = ""
        if identifiers:
            review_id = identifiers[0][1] if len(plans) == 1 else sha256(dumps(identifiers).encode()).hexdigest()

        def prepare(command: Command) -> TargetRevisionWrite | InvalidReplacements:
            writes: list[TargetRevisionWrite] = []
            for _, plan in plans:
                change = plan.prepare(command)
                if isinstance(change, InvalidReplacements):
                    return change
                writes.append(change)
            return _Writes(tuple(writes))

        review = self.render(review_id, tuple(parts)) if parts else NoRevisionDependencies()
        return TargetRevisionPlan(review_id, review, prepare)


@dataclass(frozen=True, slots=True)
class RevisionStrategies[Command, Part, Review]:
    inventory: InventoryRegistry
    entries: tuple[RevisionTargetStrategy[Command, Part], ...]
    render: Callable[[str, tuple[Part, ...]], Review]

    def __post_init__(self) -> None:
        keys = {entry.key for entry in self.entries}
        if not keys or len(keys) != len(self.entries) or keys != set(self.inventory.kinds):
            raise ValueError("Incomplete revision target registry")
        object.__setattr__(self, "entries", tuple(sorted(self.entries, key=lambda entry: entry.key.kind)))

    async def read(
        self, session: ReadSession, connector_id: UUID, scope: PinnedTargets,
    ) -> TargetRevisionEvidence[Command, Review]:
        self.inventory.require_complete(scope.targets)
        entries = [(entry.key.kind, await entry.strategy.read(session, connector_id, scope)) for entry in self.entries]
        return _Evidence(tuple(entries), frozenset(ref.kind for ref in scope.targets.references), self.render)
