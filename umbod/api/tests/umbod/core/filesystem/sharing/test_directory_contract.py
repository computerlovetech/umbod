from dataclasses import dataclass

import pytest

from umbod.core.filesystem.sharing.directory import ManagedSharingDirectory
from umbod.core.filesystem.sharing.errors import InvalidSharingPolicy, SharingPolicyUnavailable
from umbod.core.group_grants.contracts import (
    DirectoryEntry, GrantSources, GrantTargetRegistry, TargetPolicy, TargetRegistration,
)
from umbod.core.group_grants.models import GrantTarget
from umbod.core.persistence import ReadSession

from .conftest import SharingContext

_TARGET = GrantTarget(kind="worker", target_id="a" * 32)
_ENTRY = DirectoryEntry(_TARGET, "Worker")


@dataclass(frozen=True)
class _Provider:
    entries: tuple[DirectoryEntry, ...]

    async def lookup(self, target_ids: frozenset[str]) -> tuple[DirectoryEntry, ...]:
        return self.entries

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        return self.entries

    async def resolve(self, session: ReadSession, target: GrantTarget) -> GrantSources:
        raise RuntimeError("private source failure")

    def registry(self) -> GrantTargetRegistry:
        policy = TargetPolicy("replacement", frozenset({"filesystem"}), frozenset())
        registration = TargetRegistration(_TARGET.kind, policy, self.resolve, None, lambda _: self)
        return GrantTargetRegistry((registration,))


@pytest.mark.parametrize("entries", [
    (_ENTRY, _ENTRY),
    (DirectoryEntry(_TARGET, " "),),
    (DirectoryEntry(_TARGET, "Hidden\nMetadata"),),
    (DirectoryEntry(GrantTarget(kind="other", target_id=_TARGET.target_id), "Other"),),
    (DirectoryEntry(GrantTarget(kind=_TARGET.kind, target_id="b" * 32), "Other"),),
])
@pytest.mark.asyncio
async def test_invalid_or_unrequested_directory_entries_never_create_an_editable_set(
    context: SharingContext, entries: tuple[DirectoryEntry, ...],
) -> None:
    async with context.database.read_session() as session:
        directory = ManagedSharingDirectory(session, _Provider(entries).registry())
        with pytest.raises(SharingPolicyUnavailable):
            await directory.lookup(frozenset({_TARGET}))


@pytest.mark.asyncio
async def test_search_does_not_resolve_memberships_and_selection_sanitizes_provider_failures(
    context: SharingContext,
) -> None:
    async with context.database.read_session() as session:
        directory = ManagedSharingDirectory(session, _Provider((_ENTRY,)).registry())
        assert await directory.search("", 1) == (_ENTRY,)
        with pytest.raises(SharingPolicyUnavailable) as failure:
            await directory.require(_TARGET)
        assert "private" not in str(failure.value)
        with pytest.raises(InvalidSharingPolicy):
            await directory.require(GrantTarget(kind="unknown", target_id=_TARGET.target_id))
