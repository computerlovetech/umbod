from typing import Literal, Protocol
from uuid import UUID

from .configuration import (
    ConfiguredSkillSource,
    GitHubSourceConfig,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from .sources import (
    GitSkillSource,
    PublishedSkillSnapshot,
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

    async def delete(
        self, source_id: UUID, expected_version: int
    ) -> (
        Literal[True] | SkillSourceConfigurationFailure | SkillSourceVersionConflict
    ): ...


class SkillSourceAccessChecker(Protocol):
    async def verify_access(
        self, config: GitHubSourceConfig
    ) -> Literal[True] | SkillSourceReadFailure: ...


class SkillSourceReader(Protocol):
    async def read_snapshot(
        self, source: GitSkillSource
    ) -> SkillSourceSnapshot | SkillSourceReadFailure: ...


class SkillSnapshotStore(Protocol):
    async def read_source_state(
        self, source_id: str
    ) -> SkillSourceState | SkillImportConflict | None: ...

    async def stage_candidate_if_current(
        self, candidate: SkillImportCandidate
    ) -> SkillImportPreview | SkillImportConflict: ...

    async def approve_candidate(
        self, source_id: str, candidate_id: str
    ) -> PublishedSkillSnapshot | SkillImportConflict: ...
