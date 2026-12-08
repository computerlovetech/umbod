from uuid import uuid4

from umbod.core.skills.models import Skill, SkillName
from umbod.core.skills.sources import (
    GitSkillSource,
    PublishedSkillSnapshot,
    SkillImportBaseline,
    SkillImportCandidate,
    SkillImportConflict,
    SkillImportPreview,
    SkillSourceState,
    UnpublishedSkillSource,
)


class InMemorySkillStore:
    def __init__(self) -> None:
        self._sources: dict[str, SkillSourceState] = {}
        self._candidates: dict[str, tuple[str, SkillImportCandidate]] = {}

    async def list_skills(self, source_id: str) -> tuple[Skill, ...]:
        state = self._sources.get(source_id)
        if state is None or isinstance(state.published, UnpublishedSkillSource):
            return ()
        return tuple(
            sorted(state.published.snapshot.skills, key=lambda skill: skill.name)
        )

    async def find_skill(self, source_id: str, name: SkillName) -> Skill | None:
        return next(
            (
                skill
                for skill in await self.list_skills(source_id)
                if skill.name == name
            ),
            None,
        )

    async def configure_source(
        self, source_id: str, source: GitSkillSource
    ) -> SkillImportBaseline:
        state = self._sources.get(source_id)
        if state is not None and state.source == source:
            return state.baseline
        baseline = SkillImportBaseline(
            source_id=source_id,
            configuration_version=1
            if state is None
            else state.baseline.configuration_version + 1,
            publication_version=0
            if state is None
            else state.baseline.publication_version,
        )
        self._sources[source_id] = SkillSourceState(
            baseline=baseline,
            source=source,
            published=UnpublishedSkillSource() if state is None else state.published,
        )
        self._discard_candidates(source_id)
        return baseline

    async def read_source_state(self, source_id: str) -> SkillSourceState | None:
        return self._sources.get(source_id)

    async def stage_candidate_if_current(
        self, candidate: SkillImportCandidate
    ) -> SkillImportPreview | SkillImportConflict:
        if not self._matches_current(candidate.baseline):
            return SkillImportConflict.STALE_PREVIEW
        candidate_id = uuid4().hex
        self._candidates[candidate.baseline.source_id] = (candidate_id, candidate)
        return candidate.preview(candidate_id)

    async def approve_candidate(
        self, source_id: str, candidate_id: str
    ) -> PublishedSkillSnapshot | SkillImportConflict:
        pending = self._candidates.get(source_id)
        if pending is None or pending[0] != candidate_id:
            return SkillImportConflict.CANDIDATE_NOT_PENDING

        _, candidate = pending
        baseline = candidate.baseline
        state = self._sources[baseline.source_id]
        publication_version = baseline.publication_version + 1
        publication = PublishedSkillSnapshot(
            source_id=baseline.source_id,
            configuration_version=baseline.configuration_version,
            publication_version=publication_version,
            snapshot=candidate.snapshot,
        )
        self._sources[baseline.source_id] = SkillSourceState(
            baseline=SkillImportBaseline(
                source_id=baseline.source_id,
                configuration_version=baseline.configuration_version,
                publication_version=publication_version,
            ),
            source=state.source,
            published=publication,
        )
        self._discard_candidates(baseline.source_id)
        return publication

    def _matches_current(self, baseline: SkillImportBaseline) -> bool:
        state = self._sources.get(baseline.source_id)
        return state is not None and state.baseline == baseline

    def _discard_candidates(self, source_id: str) -> None:
        self._candidates.pop(source_id, None)
