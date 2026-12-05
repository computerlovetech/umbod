from .models import Skill
from .ports import SkillSourceReader, SkillStore
from .sources import (
    GitSkillSource,
    PublishedSkillSnapshot,
    SkillImportBaseline,
    SkillImportCandidate,
    SkillImportConflict,
    SkillImportPreview,
    SkillSnapshotDiff,
    SkillSourceReadFailure,
)


def _content(skill: Skill) -> tuple[bytes, dict[str, bytes]]:
    return skill.skill_md, {file.path: file.content for file in skill.files}


def _diff(before: tuple[Skill, ...], after: tuple[Skill, ...]) -> SkillSnapshotDiff:
    previous = {skill.name: skill for skill in before}
    incoming = {skill.name: skill for skill in after}
    return SkillSnapshotDiff(
        added=tuple(sorted(incoming.keys() - previous.keys())),
        changed=tuple(
            name
            for name in sorted(previous.keys() & incoming.keys())
            if _content(previous[name]) != _content(incoming[name])
        ),
        removed=tuple(sorted(previous.keys() - incoming.keys())),
    )


class SkillSync:
    def __init__(self, reader: SkillSourceReader, store: SkillStore) -> None:
        self._reader = reader
        self._store = store

    async def configure(
        self, source_id: str, source: GitSkillSource
    ) -> SkillImportBaseline:
        return await self._store.configure_source(source_id, source)

    async def prepare(
        self, source_id: str
    ) -> SkillImportPreview | SkillImportConflict | SkillSourceReadFailure:
        state = await self._store.read_source_state(source_id)
        if state is None:
            return SkillImportConflict.SOURCE_NOT_FOUND

        snapshot = await self._reader.read_snapshot(state.source)
        if isinstance(snapshot, SkillSourceReadFailure):
            return snapshot

        published = state.published
        previous = (
            published.snapshot.skills
            if isinstance(published, PublishedSkillSnapshot)
            else ()
        )
        return await self._store.stage_candidate_if_current(
            SkillImportCandidate(
                baseline=state.baseline,
                snapshot=snapshot,
                diff=_diff(previous, snapshot.skills),
            )
        )

    async def approve(
        self, candidate_id: str
    ) -> PublishedSkillSnapshot | SkillImportConflict:
        return await self._store.approve_candidate(candidate_id)
