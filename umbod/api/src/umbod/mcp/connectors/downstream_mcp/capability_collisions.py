import hmac
import json
from collections.abc import Sequence
from dataclasses import dataclass

from umbod.core.connectors.downstream_mcp.stores import ToolCatalogFound
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext
from umbod.core.signals import SignalPublisher
from umbod.mcp.connectors.downstream_mcp.capability_index import (
    CollisionKind,
    DownstreamCapabilityCollision,
    DownstreamCapabilityIndex,
)


@dataclass(frozen=True)
class _CollisionSignature:
    kind: CollisionKind
    identifier_hash: str
    membership_hash: str
    entry_count: int

    def to_diagnostic(self) -> ApplicationFailure:
        kind = ApplicationFailureKind.DOWNSTREAM_CAPABILITY_COLLISION
        _, component, operation, reason = kind.value
        return ApplicationFailure(
            kind=kind,
            attributes=(
                ("event.name", "application.failure"),
                ("component", component),
                ("operation", operation),
                ("reason", reason),
                ("outcome", "withheld"),
                ("collision.kind", self.kind),
                ("collision.identifier_hash", self.identifier_hash),
                ("collision.entry_count", self.entry_count),
            ),
            correlation=NoFailureContext(),
        )


class DownstreamCapabilityCollisionObserver:
    def __init__(self, application_failures: SignalPublisher[ApplicationFailure], fingerprint_key: bytes) -> None:
        self._application_failures = application_failures
        self._fingerprint_key = fingerprint_key
        self._current: frozenset[_CollisionSignature] = frozenset()

    def observe(self, catalogs: Sequence[tuple[str, ToolCatalogFound]]) -> None:
        current = frozenset(self._signature(collision) for collision in DownstreamCapabilityIndex.catalog_collisions(catalogs))
        added = current - self._current
        self._current = current
        for collision in sorted(added, key=lambda item: (item.kind, item.identifier_hash)):
            self._application_failures.send(collision.to_diagnostic())

    def _signature(self, collision: DownstreamCapabilityCollision) -> _CollisionSignature:
        return _CollisionSignature(
            kind=collision.kind,
            identifier_hash=self._fingerprint("identifier", collision.kind, collision.identifier),
            membership_hash=self._fingerprint("membership", *sorted(collision.owners)),
            entry_count=len(collision.owners),
        )

    def _fingerprint(self, *parts: str | tuple[str, str]) -> str:
        message = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return hmac.digest(self._fingerprint_key, message, "sha256").hex()
