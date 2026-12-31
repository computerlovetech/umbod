import asyncio
from uuid import UUID

import pytest

from tests.support.skill_grant_persistence import register_skill_group
from umbod.core.administrator.grants.group_grants import DatabaseAdministratorGrantReader
from umbod.core.administrator.grants.assignments import GroupGrantAssignments
from umbod.core.group_grants.models import GrantTarget, GroupGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetRegistry
from umbod.core.group_grants.store import DatabaseGrantStore
from umbod.core.permissions.stores.schema import (
    CONNECTOR_PERMISSION_TABLE,
    GroupConnectorPermissionRecord,
)
from umbod.core.persistence import Database, InsertCommand, ReadSession, TransactionMode
from umbod.core.skills.grant_reader import SkillGrant, read_skill_grants
from umbod.core.skills.grants import SkillResource
from umbod.infrastructure.persistence.schema_preparation import (
    prepare_application_schema,
)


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
            await DatabaseGrantStore(session, "skill", SkillGrant, registry=DEFAULT_TARGET_REGISTRY).add(
                SkillGrant(
                    target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
                    resource=SkillResource(kind="skill", source_id=UUID(source_id), name=name),
                    action="use",
                )
            )

    await seed("before")

    async def interleaving_reader(
        session: ReadSession, target: GrantTarget, *, registry: GrantTargetRegistry
    ) -> tuple[SkillGrant, ...]:
        await asyncio.wait_for(seed("after"), timeout=5)
        return await read_skill_grants(session, target, registry=registry)

    reader = DatabaseAdministratorGrantReader(database, registry=DEFAULT_TARGET_REGISTRY)
    with monkeypatch.context() as patch:
        patch.setattr(
            "umbod.core.administrator.grants.group_grants.read_skill_grants",
            interleaving_reader,
        )
        earlier = await reader.read_group_grant_snapshot(group.group_id, "all")
    later = await reader.read_group_grant_snapshot(group.group_id, "all")

    assert earlier.group == later.group == group
    assert grant_identities(earlier.assignments) == [
        ("connector", {"connector_id": "before"}),
        ("skill", {"source_id": source_id, "name": "before"}),
    ]
    assert grant_identities(later.assignments) == [
        ("connector", {"connector_id": "after"}),
        ("connector", {"connector_id": "before"}),
        ("skill", {"source_id": source_id, "name": "after"}),
        ("skill", {"source_id": source_id, "name": "before"}),
    ]
