from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from hashlib import sha256
from json import dumps
from typing import Any, cast
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from umbod.core.persistence import DatabaseSession, ReadSession

from umbod.proxies import Model

from ..managed.readiness_ports import TargetSnapshot
from ..managed.schema import ManagedTargetKey
from .models import AttentionReason
from .ports import IdentifiedTarget, PendingBinding, ProposedTarget
from .schema import version_key


@dataclass(frozen=True, slots=True)
class SetupKind[P: ProposedTarget, T: PendingBinding, R: IdentifiedTarget, C, S: TargetSnapshot]:
    kind: TargetKindId
    proposal: type[P]
    pending: type[T]
    review: type[R]
    limit: int
    normalize: Callable[[P], P]
    evidence: Callable[[P], Model]
    capture: Callable[[P, str], T]
    describe: Callable[[S, T], R | AttentionReason]
    accepts: Callable[[R, C], bool]
    generation: Callable[[ReadSession, ManagedTargetKey], Awaitable[str]]
    read: Callable[[ReadSession, UUID], Awaitable[S]]
    install: Callable[[DatabaseSession, ManagedTargetKey, C, R], Awaitable[UUID]]


type Registration = SetupKind[Any, Any, Any, Any, Any]


def _index(entries: tuple[Registration, ...], key: Callable[[Registration], type]) -> Mapping[type, Registration]:
    index = {key(entry): entry for entry in entries}
    if len(index) != len(entries):
        raise ValueError("Duplicate setup contract")
    return MappingProxyType(index)


@dataclass(frozen=True, slots=True)
class SetupSnapshot:
    revision_id: UUID
    bindings: Mapping[TargetKindId, TargetSnapshot] = field(repr=False)

    @property
    def versions(self) -> dict[TargetRef, UUID]:
        return {
            TargetRef(kind, name): binding.version
            for kind, snapshot in self.bindings.items() for name, binding in snapshot.configured.items()
        }


class SetupTargets[P: ProposedTarget, T: PendingBinding, R: IdentifiedTarget, C]:
    def __init__(self, *entries: Registration) -> None:
        if not entries or len({entry.kind for entry in entries}) != len(entries):
            raise ValueError("Expected distinct setup kinds")
        self._entries = entries
        self._proposals = _index(entries, lambda entry: entry.proposal)
        self._pending = _index(entries, lambda entry: entry.pending)
        self._reviews = _index(entries, lambda entry: entry.review)

    @property
    def kinds(self) -> frozenset[TargetKindId]:
        return frozenset(entry.kind for entry in self._entries)

    def normalize(self, proposals: tuple[P, ...]) -> tuple[P, ...]:
        counts: Counter[TargetKindId] = Counter()
        seen: set[TargetRef] = set()
        normalized = []
        for item in proposals:
            entry = self._proposals.get(type(item))
            if not entry or item.action not in ("configure", "replace"):
                raise ValueError("Unsupported setup proposal")
            ref = TargetRef(entry.kind, item.target_id)
            counts[entry.kind] += 1
            if ref in seen or counts[entry.kind] > entry.limit:
                raise ValueError("Invalid setup selection")
            seen.add(ref)
            normalized.append(entry.normalize(item))
        return tuple(normalized)

    def fingerprint(
        self, connector_id: UUID, revision_id: UUID, proposals: tuple[P, ...], configuration: dict[str, str],
    ) -> str:
        evidence = {}
        for item in proposals:
            entry = self._proposals[type(item)]
            name = version_key(TargetRef(entry.kind, item.target_id))
            details = entry.evidence(item)
            if len(proposals) == 1 and item.action == "configure":
                key = ManagedTargetKey.for_revision(connector_id, revision_id, name)
                payload = key.model_dump_json() + details.model_dump_json()
                if configuration:
                    payload += dumps(configuration, sort_keys=True)
                return sha256(payload.encode()).hexdigest()
            evidence[name] = (item.action, details.model_dump(mode="json"))
        payload = dumps([str(connector_id), str(revision_id), evidence, configuration], sort_keys=True)
        return sha256(payload.encode()).hexdigest()

    async def capture(
        self, session: ReadSession, connector_id: UUID, revision_id: UUID, proposals: tuple[P, ...],
    ) -> tuple[T, ...]:
        pending = []
        for item in proposals:
            entry = self._proposals[type(item)]
            key = ManagedTargetKey.for_revision(connector_id, revision_id, item.target_id)
            pending.append(entry.capture(item, await entry.generation(session, key)))
        return tuple(pending)

    async def read(self, session: ReadSession, connector_id: UUID, revision_id: UUID) -> SetupSnapshot | AttentionReason:
        bindings = {entry.kind: await entry.read(session, connector_id) for entry in self._entries}
        if any(snapshot.active_revision_id != revision_id for snapshot in bindings.values()):
            return "revision_changed"
        return SetupSnapshot(revision_id, MappingProxyType(bindings))

    async def review(
        self, session: ReadSession, connector_id: UUID, snapshot: SetupSnapshot, pending: tuple[T, ...],
    ) -> tuple[R, ...] | AttentionReason:
        reviews = []
        seen: set[TargetRef] = set()
        for item in pending:
            entry = self._pending.get(type(item))
            if not entry or item.action not in ("configure", "replace"):
                return "connector_unavailable"
            ref = TargetRef(entry.kind, item.target_id)
            if ref in seen:
                return "connector_unavailable"
            seen.add(ref)
            bindings = snapshot.bindings[entry.kind]
            review = entry.describe(bindings, item)
            if isinstance(review, str):
                return cast(AttentionReason, review)
            if (item.target_id in bindings.configured) != (item.action == "replace"):
                return "binding_changed"
            key = ManagedTargetKey.for_revision(connector_id, snapshot.revision_id, item.target_id)
            if await entry.generation(session, key) != item.generation:
                return "binding_changed"
            reviews.append(review)
        return tuple(reviews)

    def accepts(self, reviews: tuple[R, ...], approvals: Mapping[TargetRef, C]) -> bool:
        remaining = set(approvals)
        for item in reviews:
            entry = self._reviews.get(type(item))
            if not entry:
                return False
            ref = TargetRef(entry.kind, item.target_id)
            if ref not in remaining or not entry.accepts(item, approvals[ref]):
                return False
            remaining.remove(ref)
        return not remaining

    async def install(
        self, session: DatabaseSession, connector_id: UUID, snapshot: SetupSnapshot,
        reviews: tuple[R, ...], approvals: Mapping[TargetRef, C],
    ) -> dict[TargetRef, UUID]:
        if not self.accepts(reviews, approvals):
            raise ValueError("Invalid setup approval")
        versions = snapshot.versions
        for item in reviews:
            entry = self._reviews[type(item)]
            ref = TargetRef(entry.kind, item.target_id)
            key = ManagedTargetKey.for_revision(connector_id, snapshot.revision_id, item.target_id)
            versions[ref] = await entry.install(session, key, approvals[ref], item)
        return versions
