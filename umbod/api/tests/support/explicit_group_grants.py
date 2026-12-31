import asyncio
from typing import Literal

from pydantic import JsonValue

from umbod.core.group_grants import GrantAddition, GrantResource, Grant
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.store import (
    DatabaseGrantReader,
    DatabaseGrantStore,
)
from tests.support.groups import delete_group
from umbod.core.groups import (
    GroupDeleted,
    GroupDeletionRejection,
    GroupInstance,
    RegisterGroup,
)
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    ReadSession,
    TransactionMode,
)


class ArtifactResource(GrantResource):
    kind: Literal["artifact"]
    collection: str
    name: str

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"collection": self.collection, "name": self.name}


ArtifactAction = Literal["read", "write"]
ArtifactGrant = Grant[ArtifactResource, ArtifactAction]


def artifact_store(
    session: DatabaseSession,
) -> DatabaseGrantStore[ArtifactResource, ArtifactAction]:
    return DatabaseGrantStore(session, "artifact", ArtifactGrant, registry=DEFAULT_TARGET_REGISTRY)


def artifact_reader(
    session: ReadSession,
) -> DatabaseGrantReader[ArtifactResource, ArtifactAction]:
    return DatabaseGrantReader(session, "artifact", ArtifactGrant, registry=DEFAULT_TARGET_REGISTRY)


async def add_artifact_grant(database: Database, grant: ArtifactGrant) -> GrantAddition:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        return await artifact_store(session).add(grant)


async def add_while_deleting_group(
    writer: Database, deleter: Database, group: GroupInstance, grant: ArtifactGrant
) -> GroupDeleted | GroupDeletionRejection:
    started = asyncio.Event()

    async def delete() -> GroupDeleted | GroupDeletionRejection:
        started.set()
        return await delete_group(deleter, group.group_id)

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        async with writer.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            assert await artifact_store(session).add(grant) is GrantAddition.STORED
            deletion = tasks.create_task(delete())
            await started.wait()
    return deletion.result()


async def register_group_instance(database: Database, group_id: str) -> GroupInstance:
    await create_group_management(database).register_group(
        RegisterGroup(group_id=group_id)
    )
    group = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert group is not None
    return group
