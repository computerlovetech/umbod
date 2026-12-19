from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.persistence import Database, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ReadSession

from .ports import ManagedCatalogUnavailable
from .target_inventory import TargetDeclaration
from .readiness_ports import BindingStatus, TargetReadinessReader, TargetSnapshot


type TargetBlocker = Literal["missing_http_authentication"]
type TargetSupport = TargetBlocker | Literal["supported"]


def bindings_ready(targets: Sequence[TargetDeclaration], configured: Mapping[str, BindingStatus]) -> bool:
    return configured.keys() == {target.target_id for target in targets} and all(
        entry.available for entry in configured.values()
    )


@dataclass(frozen=True, slots=True)
class TargetCheck:
    kind: TargetKindId
    blocker: TargetBlocker
    reader: TargetReadinessReader


@dataclass(frozen=True, slots=True)
class TargetReport:
    support: TargetSupport
    snapshots: Mapping[TargetKindId, TargetSnapshot] = field(repr=False)


class TargetReadiness:
    def __init__(self, database: Database, *checks: TargetCheck) -> None:
        if not checks or len({check.kind for check in checks}) != len(checks):
            raise ValueError("Expected distinct portable target readiness checks")
        self._database = database
        self._checks = checks

    async def support(self, connector_id: UUID) -> TargetSupport:
        try:
            async with self._database.read_session() as session:
                return (await self.assess(session, connector_id)).support
        except (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise ManagedCatalogUnavailable() from None

    async def assess(self, session: ReadSession, connector_id: UUID) -> TargetReport:
        snapshots = {
            check.kind: await check.reader.read_in_session(session, connector_id) for check in self._checks
        }
        if len({snapshot.active_revision_id for snapshot in snapshots.values()}) != 1:
            raise ManagedCatalogUnavailable()
        support: TargetSupport = "supported"
        for check in self._checks:
            if not snapshots[check.kind].ready:
                support = check.blocker
                break
        return TargetReport(support, MappingProxyType(snapshots))

    async def ready_connectors(self, session: ReadSession, revisions: Mapping[str, str]) -> frozenset[str]:
        ready = frozenset(revisions)
        for check in self._checks:
            if not ready:
                break
            ready &= await check.reader.ready_connectors(session, revisions)
        return ready
