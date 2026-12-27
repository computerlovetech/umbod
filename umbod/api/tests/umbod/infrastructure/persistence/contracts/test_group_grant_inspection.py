import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

import pytest

from tests.support.skill_grant_persistence import register_skill_group
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.administrator.grants.assignments import GroupGrantAssignments
from umbod.core.groups.models import GroupInstanceId
from umbod.core.groups.stores.reads import RegisteredGroupRead
from umbod.core.permissions.stores.schema import (
    CONNECTOR_PERMISSION_TABLE,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, TransactionMode
from umbod.core.skills.grant_reader import (
    SkillGroupGrant,
    SkillGroupGrantReader,
    skill_grant_reader,
)
from umbod.core.skills.grant_schema import SKILL_GROUP_GRANT_TABLE, SkillGroupGrantRow
from umbod.infrastructure.persistence.schema_preparation import (
    prepare_application_schema,
)


class CommitBeforeSkillRead:
    def __init__(
        self, reader: SkillGroupGrantReader, commit: Callable[[], Awaitable[None]]
    ) -> None:
        self._reader = reader
        self._commit = commit

    async def list_for_group(
        self, instance_id: GroupInstanceId
    ) -> tuple[SkillGroupGrant, ...]:
        await self._commit()
        return await self._reader.list_for_group(instance_id)


def grant_identities(
    result: GroupGrantAssignments,
) -> list[tuple[str, dict[str, object]]]:
    return [
        (grant.resource.kind, dict(grant.resource.canonical_identity_fields()))
        for grant in result.grants
    ]


@pytest.mark.asyncio
async def test_group_grant_inspection_uses_one_snapshot_across_resource_kinds(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await prepare_application_schema(database)
    group = await register_skill_group(database, "team")
    source_id = str(UUID(int=1))

    async def seed(name: str) -> None:
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(
                CONNECTOR_PERMISSION_TABLE,
                InsertCommand(
                    row=GroupConnectorPermissionRecord(
                        group_id=group.group_id,
                        connector_id=name,
                    )
                ),
            )
            await session.insert(
                SKILL_GROUP_GRANT_TABLE,
                InsertCommand(
                    row=SkillGroupGrantRow(
                        group_instance_id=group.instance_id,
                        source_id=source_id,
                        skill_name=name,
                    )
                ),
            )

    await seed("before")

    async def commit() -> None:
        await asyncio.wait_for(seed("after"), timeout=5)

    def interleaving_reader(group_read: RegisteredGroupRead) -> SkillGroupGrantReader:
        return CommitBeforeSkillRead(skill_grant_reader(group_read), commit)

    reader = DatabaseAdministratorGrantReader(database)
    with monkeypatch.context() as patch:
        patch.setattr(
            "umbod.core.administrator.grants.group_grants.skill_grant_reader",
            interleaving_reader,
        )
        earlier = await reader.list_group_grants(group.group_id, "all")
    later = await reader.list_group_grants(group.group_id, "all")

    assert grant_identities(earlier) == [
        ("connector", {"connector_id": "before"}),
        ("skill", {"source_id": source_id, "name": "before"}),
    ]
    assert grant_identities(later) == [
        ("connector", {"connector_id": "after"}),
        ("connector", {"connector_id": "before"}),
        ("skill", {"source_id": source_id, "name": "after"}),
        ("skill", {"source_id": source_id, "name": "before"}),
    ]
