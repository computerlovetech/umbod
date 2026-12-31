from collections.abc import Callable
from hmac import compare_digest

from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    InsertCommand,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
)

from .errors import AgentGroupNotFound
from .models import (
    AgentCredentialMetadata,
    AgentCredentialStatus,
    StoredAgentCredential,
)
from .schema import (
    AGENT_CREDENTIAL_REMOVED,
    AGENT_CREDENTIAL_TABLE,
    AGENT_ID,
    AgentCredentialKey,
    AgentCredentialRow,
)


def _row(record: StoredAgentCredential) -> AgentCredentialRow:
    return AgentCredentialRow(
        agent_id=record.metadata.agent_id,
        metadata=record.metadata,
        digest=record.digest,
        removed=record.removed,
    )


async def _find_row(session: ReadSession, agent_id: str) -> AgentCredentialRow | None:
    return await session.find_one(
        AGENT_CREDENTIAL_TABLE,
        Query(Equals(AGENT_ID, agent_id), AllFields(), Unordered()),
    )


async def read_agent_in_session(
    session: ReadSession, agent_id: str
) -> StoredAgentCredential | None:
    row = await _find_row(session, agent_id)
    if row is None or row.removed:
        return None
    return StoredAgentCredential(
        metadata=row.metadata, digest=row.digest, removed=False
    )


async def _require_current_groups(
    session: ReadSession, record: StoredAgentCredential
) -> None:
    for membership in record.metadata.memberships:
        group = await read_group_instance(session, membership.group_id)
        if group is None or group.instance_id != membership.instance_id:
            raise AgentGroupNotFound("Agent group instance no longer exists")


class DatabaseAgentCredentialStore:
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._database = database
        self._registry = registry

    async def insert(self, record: StoredAgentCredential) -> bool:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            await _require_current_groups(session, record)
            return await session.insert(
                AGENT_CREDENTIAL_TABLE, InsertCommand(row=_row(record))
            )

    async def find(self, agent_id: str) -> StoredAgentCredential | None:
        async with self._database.read_session() as session:
            row = await _find_row(session, agent_id)
        if row is None:
            return None
        return StoredAgentCredential(
            metadata=row.metadata,
            digest=row.digest,
            removed=row.removed,
        )

    async def list_agents(self) -> tuple[AgentCredentialMetadata, ...]:
        async with self._database.read_session() as session:
            rows = await session.find_many(
                AGENT_CREDENTIAL_TABLE,
                Query(
                    Equals(AGENT_CREDENTIAL_REMOVED, False), AllFields(), Unordered()
                ),
            )
        return tuple(row.metadata for row in sorted(rows, key=lambda row: row.agent_id))

    async def compare_and_replace(
        self,
        previous: StoredAgentCredential,
        build_replacement: Callable[[], StoredAgentCredential],
    ) -> bool:
        agent_id = previous.metadata.agent_id
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            current = await _find_row(session, agent_id)
            if (
                current is None
                or current.metadata != previous.metadata
                or current.removed
                or previous.removed
            ):
                return False
            if not compare_digest(current.digest, previous.digest):
                return False
            replacement = build_replacement()
            metadata = replacement.metadata
            if (
                metadata.agent_id != agent_id
                or metadata.revision != previous.metadata.revision + 1
            ):
                raise ValueError("Invalid agent identity or revision")
            revoking = (
                previous.metadata.status is not AgentCredentialStatus.REVOKED
                and metadata.status is AgentCredentialStatus.REVOKED
            )
            if not (revoking or replacement.removed):
                await _require_current_groups(session, replacement)
            if replacement.removed:
                from umbod.core.group_grants.lifecycle import (
                    delete_target_grants_in_session,
                )
                from umbod.core.group_grants.models import AgentGrantTarget

                target = AgentGrantTarget(kind="agent", agent_id=agent_id)
                await delete_target_grants_in_session(session, target, registry=self._registry)
            await session.upsert(
                AGENT_CREDENTIAL_TABLE,
                UpsertCommand(
                    key=AgentCredentialKey(agent_id=agent_id), row=_row(replacement)
                ),
            )
        return True
