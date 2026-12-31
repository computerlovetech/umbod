from tests.support.skill_snapshot_persistence import RecordingReader
from umbod.core.callers import (
    AuthenticationProvenance, CallerContext, CallerSnapshot, DeclaredIssuer, GroupMembership, SubjectIdentity,
)
from umbod.core.groups import GroupInstance, RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import Database
from umbod.core.skills import (
    PublishedSkillSnapshot,
    Skill,
    SkillImportPreview,
    SkillSnapshotStore,
    SkillSourceSnapshot,
    SkillSync,
)
from umbod.core.skills.configuration import ConfiguredSkillSource


def group_skill_caller(*group_ids: str) -> CallerSnapshot:
    return CallerSnapshot(
        caller=CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://issuer.example"), subject="reader"),
        ),
        groups=GroupMembership(group_ids=group_ids),
        direct_grants_allowed=False,
    )


async def register_skill_group(database: Database, group_id: str) -> GroupInstance:
    await create_group_management(database).register_group(
        RegisterGroup(group_id=group_id)
    )
    group = await DatabaseGroupInstanceLookup(database).find_group_instance(group_id)
    assert group is not None
    return group


async def preview_skills(
    store: SkillSnapshotStore, source: ConfiguredSkillSource, commit: str, *names: str
) -> SkillImportPreview:
    snapshot = SkillSourceSnapshot(
        commit_id=commit,
        skills=tuple(
            Skill(
                name=name,
                description="Work instructions",
                skill_md=f"---\nname: {name}\ndescription: Work instructions\n---\n{commit}\n".encode(),
                files=(),
            )
            for name in names
        ),
    )
    result = await SkillSync(RecordingReader(snapshot), store).prepare(
        str(source.id), source.configuration_version
    )
    assert isinstance(result, SkillImportPreview)
    return result


async def publish_skills(
    store: SkillSnapshotStore, source: ConfiguredSkillSource, commit: str, *names: str
) -> PublishedSkillSnapshot:
    preview = await preview_skills(store, source, commit, *names)
    result = await store.approve_candidate(str(source.id), preview.candidate_id)
    assert isinstance(result, PublishedSkillSnapshot)
    return result
