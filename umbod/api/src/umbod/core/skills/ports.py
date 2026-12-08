from typing import Protocol
from uuid import UUID

from .configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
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


class SkillSourceConfigurationStore(Protocol):
    async def create(
        self, source: SkillSourceDefinition
    ) -> ConfiguredSkillSource | SkillSourceConfigurationFailure: ...

    async def list_sources(
        self,
    ) -> tuple[ConfiguredSkillSource, ...] | SkillSourceConfigurationFailure: ...

    async def get(
        self, source_id: UUID
    ) -> ConfiguredSkillSource | SkillSourceConfigurationFailure: ...

    async def replace(
        self, source_id: UUID, expected_version: int, source: SkillSourceDefinition
    ) -> (
        ConfiguredSkillSource
        | SkillSourceConfigurationFailure
        | SkillSourceVersionConflict
    ): ...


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
