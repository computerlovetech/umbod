from typing import Literal, Protocol
from uuid import UUID

from umbod.proxies import Model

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


class SourceDefinition(Protocol):
    @property
    def type(self) -> str: ...

    @property
    def config(self) -> Model: ...


class SavedSource(Protocol):
    @property
    def configuration_version(self) -> int: ...

    @property
    def source(self) -> SourceDefinition: ...


class SourceWriter[Definition: SourceDefinition, Saved: SavedSource](Protocol):
    async def create(
        self, source: Definition
    ) -> Saved | SkillSourceConfigurationFailure: ...

    async def get(
        self, source_id: UUID
    ) -> Saved | SkillSourceConfigurationFailure: ...

    async def replace(
        self, source_id: UUID, expected_version: int, source: Definition
    ) -> Saved | SkillSourceConfigurationFailure | SkillSourceVersionConflict: ...


class SkillSourceConfigurationStore(
    SourceWriter[SkillSourceDefinition, ConfiguredSkillSource], Protocol
):
    async def list_sources(
        self,
    ) -> tuple[ConfiguredSkillSource, ...] | SkillSourceConfigurationFailure: ...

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
