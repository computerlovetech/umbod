import asyncio
import json
from typing import Literal, cast

import pytest
from pydantic import JsonValue, ValidationError

from tests.support.explicit_group_grants import (
    ArtifactGrant,
    ArtifactResource,
    add_artifact_grant,
    artifact_reader,
    artifact_store,
    register_group_instance,
)
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupDeleted
from umbod.core.group_grants import (
    Grant,
    GrantAddition,
    GrantResource,
    GroupGrantTarget,
)
from umbod.core.group_grants.store import (
    DatabaseGrantReader,
    DatabaseGrantStore,
)
from umbod.core.groups import GroupInUse

from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    KeyCodec,
    Query,
    ReadSession,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
    TransactionMode,
    Unordered,
    UpsertCommand,
)


class ReportResource(GrantResource):
    kind: Literal["report"]
    number: int
    scope: Literal["single", "related"]
    tags: frozenset[str]

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {
            "number": self.number,
            "scope": self.scope,
            "tags": [tag for tag in sorted(self.tags)],
        }


ReportGrant = Grant[ReportResource, Literal["read"]]


_ARTIFACT_IDENTITY = TableIdentity("test_artifacts")
_ARTIFACT_KIND = Field[ArtifactResource, str](_ARTIFACT_IDENTITY, "kind", TextCodec())
_ARTIFACT_COLLECTION = Field[ArtifactResource, str](
    _ARTIFACT_IDENTITY, "collection", TextCodec()
)
_ARTIFACT_NAME = Field[ArtifactResource, str](_ARTIFACT_IDENTITY, "name", TextCodec())
_ARTIFACT_FIELDS = cast(
    tuple[Field[ArtifactResource, object], ...],
    (_ARTIFACT_KIND, _ARTIFACT_COLLECTION, _ARTIFACT_NAME),
)
_ARTIFACT_TABLE = Table(
    _ARTIFACT_IDENTITY,
    RowCodec(ArtifactResource, _ARTIFACT_FIELDS),
    KeyCodec(ArtifactResource, _ARTIFACT_FIELDS),
)


class CancelResourceRemoval(Exception):
    pass


def artifact_key(resource: ArtifactResource) -> AllOf[ArtifactResource]:
    return AllOf(
        (
            Equals(_ARTIFACT_KIND, resource.kind),
            Equals(_ARTIFACT_COLLECTION, resource.collection),
            Equals(_ARTIFACT_NAME, resource.name),
        )
    )


async def artifact_exists(session: ReadSession, resource: ArtifactResource) -> bool:
    return (
        await session.find_one(
            _ARTIFACT_TABLE, Query(artifact_key(resource), AllFields(), Unordered())
        )
        is not None
    )


async def remove_artifact(session: DatabaseSession, resource: ArtifactResource) -> int:
    await session.delete(_ARTIFACT_TABLE, DeleteQuery(artifact_key(resource)))
    return await artifact_store(session).revoke_resource(resource)


async def rollback_resource_removal(
    database: Database, resource: ArtifactResource
) -> None:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await remove_artifact(session, resource)
        raise CancelResourceRemoval


@pytest.mark.asyncio
async def test_exact_identity_preserves_other_groups_resources_actions_and_kinds(
    database: Database,
) -> None:
    group = await register_group_instance(database, "Reviewers")
    other_group = await register_group_instance(database, "reviewers")
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    other_target = GroupGrantTarget(kind="group", instance_id=other_group.instance_id)
    resource = ArtifactResource(kind="artifact", collection="a/b", name="c")
    read = ArtifactGrant(target=target, resource=resource, action="read")
    reordered = ArtifactGrant.model_validate_json(
        json.dumps(
            {
                "action": "read",
                "resource": {"name": "c", "kind": "artifact", "collection": "a/b"},
                "target": target.model_dump(),
            }
        )
    )
    write = ArtifactGrant(target=target, resource=resource, action="write")
    other_artifact = ArtifactGrant(
        target=target,
        action="read",
        resource=ArtifactResource(kind="artifact", collection="a", name="b/c"),
    )
    other_assignment = ArtifactGrant(
        target=other_target,
        resource=resource,
        action="read",
    )
    report = ReportGrant(
        target=target,
        action="read",
        resource=ReportResource(
            kind="report",
            number=42,
            scope="related",
            tags=frozenset({"legal", "review"}),
        ),
    )

    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        artifacts = artifact_store(session)
        reports = DatabaseGrantStore(session, "report", ReportGrant, registry=DEFAULT_TARGET_REGISTRY)
        for grant in (read, reordered, write, other_artifact, other_assignment):
            assert await artifacts.add(grant) is GrantAddition.STORED
        assert await reports.add(report) is GrantAddition.STORED
        assert set(await artifacts.list_for_scope("")) == {
            read,
            write,
            other_artifact,
            other_assignment,
        }
        assert set(await artifacts.list_for_target(target)) == {
            read,
            write,
            other_artifact,
        }
        assert len(await artifacts.list_for_target(target)) == 3
        assert await artifacts.revoke(read)
        assert not await artifacts.revoke(read)

    async with database.read_session() as session:
        reader = artifact_reader(session)
        assert set(await reader.list_for_target(target)) == {write, other_artifact}
        assert await reader.list_for_target(other_target) == (other_assignment,)
        assert await DatabaseGrantReader(
            session, "report", ReportGrant,
            registry=DEFAULT_TARGET_REGISTRY,
        ).list_for_target(target) == (report,)


@pytest.mark.parametrize(
    "override",
    [
        {"action": "invoke"},
        {"resource": {"kind": "report", "number": 1}},
        {"resource": {"kind": "artifact", "collection": "alpha"}},
        {"target": {"kind": "group", "instance_id": "public-group-id"}},
        {"target": {"instance_id": "a" * 32}},
        {"target": {"kind": "unknown", "instance_id": "a" * 32}},
        {"target": {"kind": "group", "agent_id": "a" * 32}},
        {"target": {"kind": "agent", "agent_id": "a" * 32, "instance_id": "a" * 32}},
        {"target": {"kind": "agent", "target_id": "A" * 32}},
        {"target": {"kind": " Agent", "target_id": "a" * 32}},
    ],
)
def test_contract_rejects_invalid_domain_shape(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ArtifactGrant.model_validate(
            {
                "target": {"kind": "group", "target_id": "a" * 32},
                "resource": {"kind": "artifact", "collection": "alpha", "name": "beta"},
                "action": "read",
                **override,
            }
        )


@pytest.mark.asyncio
async def test_resource_kind_can_distinguish_its_own_scope(database: Database) -> None:
    group = await register_group_instance(database, "team")
    tags = frozenset({"legal", "review"})
    single = ReportResource(kind="report", number=42, scope="single", tags=tags)
    related = ReportResource(kind="report", number=42, scope="related", tags=tags)
    single_grant = ReportGrant(
        target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
        resource=single,
        action="read",
    )
    related_grant = ReportGrant(
        target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
        resource=related,
        action="read",
    )

    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = DatabaseGrantStore(session, "report", ReportGrant, registry=DEFAULT_TARGET_REGISTRY)
        assert await store.add(single_grant) is GrantAddition.STORED
        assert await store.add(related_grant) is GrantAddition.STORED
        assert await store.revoke_resource(single) == 1
        assert await store.list_for_target(
            GroupGrantTarget(kind="group", instance_id=group.instance_id)
        ) == (related_grant,)


@pytest.mark.asyncio
async def test_resource_cleanup_is_atomic_and_releases_groups(
    database: Database,
) -> None:
    first = await register_group_instance(database, "first")
    second = await register_group_instance(database, "second")
    resource = ArtifactResource(kind="artifact", collection="alpha", name="β")
    remaining_resource = ArtifactResource(kind="artifact", collection="alpha", name="γ")
    await database.ensure_schema((_ARTIFACT_TABLE,))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.upsert(_ARTIFACT_TABLE, UpsertCommand(key=resource, row=resource))
        store = artifact_store(session)
        for instance_id in (first.instance_id, second.instance_id):
            for action in ("read", "write"):
                assert (
                    await store.add(
                        ArtifactGrant(
                            target=GroupGrantTarget(
                                kind="group", instance_id=instance_id
                            ),
                            resource=resource,
                            action=action,
                        )
                    )
                    is GrantAddition.STORED
                )
        await store.add(
            ArtifactGrant(
                target=GroupGrantTarget(kind="group", instance_id=second.instance_id),
                resource=remaining_resource,
                action="read",
            )
        )
    assert await delete_group(database, first.group_id) == GroupInUse()

    with pytest.raises(CancelResourceRemoval):
        await rollback_resource_removal(database, resource)
    assert await delete_group(database, first.group_id) == GroupInUse()
    async with database.read_session() as session:
        assert await artifact_exists(session, resource)

    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = artifact_store(session)
        assert await remove_artifact(session, resource) == 4
        assert await store.revoke_resource(resource) == 0
        assert tuple(
            grant.resource
            for grant in await store.list_for_target(
                GroupGrantTarget(kind="group", instance_id=second.instance_id)
            )
        ) == (remaining_resource,)
    async with database.read_session() as session:
        assert not await artifact_exists(session, resource)
    assert await delete_group(database, first.group_id) == GroupDeleted()
    assert await delete_group(database, second.group_id) == GroupInUse()


@pytest.mark.asyncio
async def test_recreated_group_does_not_inherit_grants_or_accept_a_stale_id(
    database: Database,
) -> None:
    old = await register_group_instance(database, "team")
    assert await delete_group(database, old.group_id) == GroupDeleted()
    current = await register_group_instance(database, old.group_id)
    grant = ArtifactGrant(
        target=GroupGrantTarget(kind="group", instance_id=old.instance_id),
        action="read",
        resource=ArtifactResource(kind="artifact", collection="alpha", name="beta"),
    )

    assert current.instance_id != old.instance_id
    assert await add_artifact_grant(database, grant) is GrantAddition.TARGET_NOT_FOUND
    async with database.read_session() as session:
        reader = artifact_reader(session)
        assert (
            await reader.list_for_target(
                GroupGrantTarget(kind="group", instance_id=current.instance_id)
            )
            == ()
        )
        assert await reader.list_for_target(grant.target) == ()


@pytest.mark.asyncio
async def test_concurrent_add_and_group_delete_cannot_leave_an_orphan(
    database: Database,
) -> None:
    group = await register_group_instance(database, "team")
    grant = ArtifactGrant(
        target=GroupGrantTarget(kind="group", instance_id=group.instance_id),
        action="read",
        resource=ArtifactResource(kind="artifact", collection="alpha", name="beta"),
    )

    deletion, addition = await asyncio.gather(
        delete_group(database, group.group_id),
        add_artifact_grant(database, grant),
    )

    async with database.read_session() as session:
        listed = await artifact_reader(session).list_for_target(grant.target)
    if addition is GrantAddition.STORED:
        assert deletion == GroupInUse()
        assert listed == (grant,)
    else:
        assert addition is GrantAddition.TARGET_NOT_FOUND
        assert deletion == GroupDeleted()
        assert listed == ()
