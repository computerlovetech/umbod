from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId

from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.portable.managed.readiness_ports import BindingStatus
from umbod.core.connectors.portable.managed.target_readiness import TargetCheck, TargetReadiness
from umbod.core.persistence import Database, ReadSession


@dataclass(frozen=True)
class _Snapshot:
    active_revision_id: UUID
    ready: bool
    configured: Mapping[str, BindingStatus]


@dataclass(frozen=True)
class _Reader:
    revision: UUID
    supported: frozenset[str]

    async def read_in_session(self, session: ReadSession, connector_id: UUID) -> _Snapshot:
        return _Snapshot(self.revision, str(connector_id) in self.supported, {})

    async def ready_connectors(self, session: ReadSession, revisions: Mapping[str, str]) -> frozenset[str]:
        return self.supported.intersection(revisions)


def _check(name: str, revision: UUID, *supported: UUID) -> TargetCheck:
    reader = _Reader(revision, frozenset(map(str, supported)))
    return TargetCheck(TargetKindId(name), "missing_http_authentication", reader)


@pytest.mark.asyncio
async def test_readiness_requires_all_target_kinds_for_single_and_batch_reads(catalog_database: Database) -> None:
    revision, first, both, second = uuid4(), uuid4(), uuid4(), uuid4()
    readiness = TargetReadiness(
        catalog_database, _check("first", revision, first, both), _check("second", revision, second, both),
    )
    assert await readiness.support(both) == "supported"
    assert await readiness.support(first) != "supported"
    assert await readiness.support(second) != "supported"
    revisions = {str(key): str(revision) for key in (first, both, second)}
    async with catalog_database.read_session() as session:
        assert await readiness.ready_connectors(session, revisions) == {str(both)}


@pytest.mark.asyncio
async def test_readers_cannot_authorize_different_revisions(catalog_database: Database) -> None:
    connector = uuid4()
    readiness = TargetReadiness(
        catalog_database, _check("first", uuid4(), connector), _check("second", uuid4(), connector),
    )
    with pytest.raises(ManagedCatalogUnavailable):
        await readiness.support(connector)


def test_checks_cannot_be_empty_or_repeat_a_kind(catalog_database: Database) -> None:
    with pytest.raises(ValueError, match="distinct portable target readiness checks"):
        TargetReadiness(catalog_database)
    with pytest.raises(ValueError, match="distinct portable target readiness checks"):
        TargetReadiness(catalog_database, _check("same", uuid4()), _check("same", uuid4()))
