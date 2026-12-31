from dataclasses import dataclass
from itertools import batched
from typing import cast

from umbod.core.group_grants.contracts import DirectoryEntry, GrantTargetNotFound
from umbod.core.group_grants.models import AgentGrantTarget
from umbod.core.groups.models import GroupInstance
from umbod.core.identity import UuidHex
from umbod.core.persistence import (
    AllOf, Equals, Field, Fields, GreaterThan, OneOf, OrderBy, Predicate, Query, ReadSession,
)

from .models import AgentCredentialMetadata, AgentTokenModel
from .schema import (
    AGENT_CREDENTIAL_REMOVED, AGENT_CREDENTIAL_TABLE, AGENT_ID, AGENT_METADATA, AgentCredentialRow,
)


def _display_text(value: str) -> str:
    return "".join(char if char.isprintable() else "\ufffd" for char in " ".join(value.split()))


class _AgentRecord(AgentTokenModel):
    agent_id: UuidHex
    metadata: AgentCredentialMetadata

    def entry(self) -> DirectoryEntry:
        if self.agent_id != self.metadata.agent_id:
            raise ValueError("Inconsistent agent identity")
        target = AgentGrantTarget(kind="agent", agent_id=self.agent_id)
        return DirectoryEntry(target, _display_text(self.metadata.display_name))


_BATCH_SIZE = 200
_PROJECTION = Fields(
    _AgentRecord,
    cast(tuple[Field[AgentCredentialRow, object], ...], (AGENT_ID, AGENT_METADATA)),
)


@dataclass(frozen=True, slots=True)
class AgentDirectory:
    session: ReadSession

    async def _page(self, predicate: Predicate[AgentCredentialRow]) -> tuple[DirectoryEntry, ...]:
        rows = await self.session.find_many(
            AGENT_CREDENTIAL_TABLE,
            Query(
                AllOf((Equals(AGENT_CREDENTIAL_REMOVED, False), predicate)),
                _PROJECTION, OrderBy((AGENT_ID,)), limit=_BATCH_SIZE,
            ),
        )
        return tuple(row.entry() for row in rows)

    async def memberships(self, agent_id: str) -> tuple[GroupInstance, ...]:
        row = await self.session.find_one(
            AGENT_CREDENTIAL_TABLE,
            Query(
                AllOf((Equals(AGENT_CREDENTIAL_REMOVED, False), Equals(AGENT_ID, agent_id))),
                _PROJECTION, OrderBy((AGENT_ID,)),
            ),
        )
        if row is None or row.agent_id != agent_id or row.metadata.agent_id != agent_id:
            raise GrantTargetNotFound
        return row.metadata.memberships

    async def search(self, query: str, limit: int) -> tuple[DirectoryEntry, ...]:
        needle = _display_text(query).casefold()
        matches: list[DirectoryEntry] = []
        cursor = ""
        while page := await self._page(GreaterThan(AGENT_ID, cursor)):
            matches.extend(
                entry for entry in page
                if needle in entry.label.casefold() or needle in entry.target.target_id
            )
            matches.sort(key=lambda entry: (entry.label.casefold(), entry.target.target_id))
            del matches[limit:]
            if len(page) < _BATCH_SIZE:
                break
            cursor = page[-1].target.target_id
        return tuple(matches)

    async def lookup(self, target_ids: frozenset[str]) -> tuple[DirectoryEntry, ...]:
        entries: list[DirectoryEntry] = []
        for batch in batched(sorted(target_ids), _BATCH_SIZE):
            entries.extend(await self._page(OneOf(AGENT_ID, batch)))
        return tuple(entries)
