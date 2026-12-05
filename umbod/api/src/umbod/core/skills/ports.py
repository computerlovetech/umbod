from typing import Protocol

from .models import Skill, SkillName
from .sources import (
    GitSkillSource,
    PublishedSkillSnapshot,
    SkillImportBaseline,
    SkillImportCandidate,
    SkillImportConflict,
    SkillImportPreview,
    SkillSourceReadFailure,
    SkillSourceSnapshot,
    SkillSourceState,
)


class SkillSourceReader(Protocol):
    async def read_snapshot(
        self, source: GitSkillSource
    ) -> SkillSourceSnapshot | SkillSourceReadFailure: ...


class SkillStore(Protocol):
    async def list_skills(self, source_id: str) -> tuple[Skill, ...]: ...

    async def find_skill(self, source_id: str, name: SkillName) -> Skill | None: ...

    async def configure_source(
        self, source_id: str, source: GitSkillSource
    ) -> SkillImportBaseline: ...

    async def read_source_state(self, source_id: str) -> SkillSourceState | None: ...

    async def stage_candidate_if_current(
        self, candidate: SkillImportCandidate
    ) -> SkillImportPreview | SkillImportConflict: ...

    async def approve_candidate(
        self, candidate_id: str
    ) -> PublishedSkillSnapshot | SkillImportConflict: ...
