from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Never
from uuid import UUID, uuid4

import pytest
from umbod_sdk.connectors.api.targets import TargetKindId, TargetRef

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.connectors.sdk.managed.schema import ManagedTargetKey
from umbod.core.connectors.sdk.managed.target_binding_store import BindingChange
from umbod.core.connectors.sdk.setup.schema import version_key
from umbod.core.connectors.sdk.setup.targets import SetupKind, SetupSnapshot, SetupTargets
from umbod.core.persistence import ReadSession, TransactionMode
from umbod.proxies import Model


@dataclass(frozen=True)
class _Lookup:
    target_id: str
    action: str
    limit: int


@dataclass(frozen=True)
class _Search:
    target_id: str
    action: str
    locale: str


@dataclass(frozen=True)
class _PendingLookup(_Lookup):
    generation: str


@dataclass(frozen=True)
class _PendingSearch(_Search):
    generation: str


class _Limit(Model):
    limit: int


class _Locale(Model):
    locale: str


@dataclass(frozen=True)
class _Binding:
    version: UUID
    available: bool


@dataclass(frozen=True)
class _Snapshot:
    active_revision_id: UUID
    configured: dict[str, _Binding]
    ready: bool


_LOOKUP = TargetKindId("lookup")
_SEARCH = TargetKindId("search")
_LEFT = TargetRef(_LOOKUP, "shared")
_RIGHT = TargetRef(_SEARCH, "shared")
_PROPOSALS = (_Lookup("shared", "configure", 4), _Search("shared", "configure", "da"))
type _Registry = SetupTargets[_Lookup | _Search, _PendingLookup | _PendingSearch, _Lookup | _Search, int | str]


class _Store:
    def __init__(self) -> None:
        self.revision = uuid4()
        self.generation = "initial"
        self.other = uuid4()
        self.edits: dict[TargetRef, int | str] = {}

    async def read(self, session: ReadSession, connector_id: UUID) -> _Snapshot:
        return _Snapshot(self.revision, {"other": _Binding(self.other, True)}, False)

    async def current(self, session: ReadSession, key: ManagedTargetKey) -> str:
        return self.generation

    def lookup_changes(self, edits: Mapping[str, int], versions: Mapping[str, UUID]) -> BindingChange:
        self.edits.update({TargetRef(_LOOKUP, name): value for name, value in edits.items()})
        assert versions == {}
        return self.unused

    def search_changes(self, edits: Mapping[str, str], versions: Mapping[str, UUID]) -> BindingChange:
        self.edits.update({TargetRef(_SEARCH, name): value for name, value in edits.items()})
        assert versions == {}
        return self.unused

    async def unused(self, *args: object) -> Never:
        pytest.fail("Setup selects changes without installing them")

    def lookup(self) -> SetupKind[_Lookup, _PendingLookup, _Lookup, int, _Snapshot]:
        return SetupKind(
            _LOOKUP, _Lookup, _PendingLookup, _Lookup, 1, lambda item: item, lambda item: _Limit(limit=item.limit),
            lambda item, generation: _PendingLookup(item.target_id, item.action, item.limit, generation),
            lambda snapshot, item: _Lookup(item.target_id, item.action, item.limit),
            lambda review, value: isinstance(value, int) and value <= review.limit,
            self.current, self.read, self.lookup_changes,
        )

    def search(self) -> SetupKind[_Search, _PendingSearch, _Search, str, _Snapshot]:
        return SetupKind(
            _SEARCH, _Search, _PendingSearch, _Search, 1, lambda item: item, lambda item: _Locale(locale=item.locale),
            lambda item, generation: _PendingSearch(item.target_id, item.action, item.locale, generation),
            lambda snapshot, item: _Search(item.target_id, item.action, item.locale),
            lambda review, value: value == review.locale,
            self.current, self.read, self.search_changes,
        )


@pytest.mark.asyncio
async def test_mixed_review_binds_exact_approvals_and_preserves_unlisted_versions() -> None:
    store = _Store()
    registry: _Registry = SetupTargets(store.lookup(), store.search())
    connector = uuid4()
    proposals = registry.normalize(_PROPOSALS)
    fingerprint = registry.fingerprint(connector, store.revision, proposals, {})
    assert fingerprint == registry.fingerprint(connector, store.revision, proposals[::-1], {})
    assert fingerprint != registry.fingerprint(connector, store.revision, proposals[:1], {})
    assert version_key(_LEFT) != version_key(_RIGHT)

    database = create_inmemory_runtime().database
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        pending = await registry.capture(session, connector, store.revision, proposals)
        assert await registry.read(session, connector, uuid4()) == "revision_changed"
        snapshot = await registry.read(session, connector, store.revision)
        assert isinstance(snapshot, SetupSnapshot)
        reviews = await registry.review(session, connector, snapshot, pending)
        assert reviews == proposals
        assert not registry.accepts(reviews, {_LEFT: 4})
        assert not registry.accepts(reviews, {_RIGHT: 4, _LEFT: "da"})
        assert not registry.accepts(reviews, {_LEFT: 5, _RIGHT: "da"})
        assert not store.edits
        assert registry.accepts(reviews, {_LEFT: 4, _RIGHT: "da"})
        assert len(registry.changes(snapshot, {_LEFT: 4, _RIGHT: "da"})) == 2
        assert store.edits == {_LEFT: 4, _RIGHT: "da"}
        versions = snapshot.versions
        assert versions[TargetRef(_LOOKUP, "other")] == versions[TargetRef(_SEARCH, "other")] == store.other
        store.generation = "changed"
        assert await registry.review(session, connector, snapshot, pending) == "binding_changed"


def test_rejects_duplicate_or_unsupported_proposals_and_ambiguous_registrations() -> None:
    entry = _Store().lookup()
    registry: _Registry = SetupTargets(entry)
    with pytest.raises(ValueError, match="Unsupported setup proposal"):
        registry.normalize(_PROPOSALS)
    with pytest.raises(ValueError, match="Invalid setup selection"):
        registry.normalize((_PROPOSALS[0], _PROPOSALS[0]))
    with pytest.raises(ValueError, match="Expected distinct setup kinds"):
        SetupTargets(entry, entry)
    with pytest.raises(ValueError, match="Duplicate setup contract"):
        SetupTargets(entry, replace(entry, kind=_SEARCH))
