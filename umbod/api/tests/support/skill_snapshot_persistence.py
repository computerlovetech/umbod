from typing import Literal
from uuid import UUID

from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database, TransactionMode
from umbod.core.skills import (
    GitSkillSource,
    Skill,
    SkillFile,
    SkillImportPreview,
    SkillSnapshotStore,
    SkillSourceSnapshot,
    SkillSync,
)
from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    GitHubAppRepositoryAccess,
    GitHubSourceConfig,
    GitHubSourceDefinition,
)
from umbod.core.skills.deletion import (
    SourceDeletionFailure,
    delete_prepared_skill_source_in_session,
    prepare_delete_skill_source_in_session,
)
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


def skill_source_definition(ref: str) -> GitHubSourceDefinition:
    return GitHubSourceDefinition(
        name="Team skills",
        type="github",
        config=GitHubSourceConfig(
            repository_url="https://github.com/owner/team-skills",
            ref=ref,
            directory="skills",
            access=GitHubAppRepositoryAccess(type="github_app", connection_id="team"),
        ),
    )


def skill_source_snapshot(commit_id: str) -> SkillSourceSnapshot:
    return SkillSourceSnapshot(
        commit_id=commit_id,
        skills=(
            Skill(
                name="triage",
                description="Triage new issues.",
                skill_md=b"---\r\nname: triage\r\ndescription: Triage new issues.\r\n---\r\n",
                files=(SkillFile(path="data/labels.bin", content=b"\x00\xff\x80\r\n"),),
            ),
        ),
    )


class RecordingReader:
    def __init__(self, snapshot: SkillSourceSnapshot) -> None:
        self._snapshot = snapshot
        self.calls: list[GitSkillSource] = []

    async def read_snapshot(self, source: GitSkillSource) -> SkillSourceSnapshot:
        self.calls.append(source)
        return self._snapshot


async def configure_skill_source(database: Database) -> ConfiguredSkillSource:
    source = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).create(
        skill_source_definition("main")
    )
    assert isinstance(source, ConfiguredSkillSource)
    return source


async def delete_skill_source(
    database: Database, source_id: UUID, version: int
) -> Literal[True] | SourceDeletionFailure:
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        target = await prepare_delete_skill_source_in_session(session, source_id, version, registry=DEFAULT_TARGET_REGISTRY)
        if isinstance(target, SourceDeletionFailure):
            return target
        return await delete_prepared_skill_source_in_session(session, target, registry=DEFAULT_TARGET_REGISTRY)


async def preview_skill_snapshot(
    store: SkillSnapshotStore,
    source: ConfiguredSkillSource,
    commit_id: str,
) -> SkillImportPreview:
    result = await SkillSync(
        RecordingReader(skill_source_snapshot(commit_id)), store
    ).prepare(str(source.id), source.configuration_version)
    assert isinstance(result, SkillImportPreview)
    return result
