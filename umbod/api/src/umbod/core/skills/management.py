from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from .configuration import (
    ConfiguredSkillSource,
    SkillSourceConfigurationFailure,
    SkillSourceDefinition,
    SkillSourceVersionConflict,
)
from .ports import (
    SavedSource,
    SkillSourceAccessChecker,
    SourceDefinition,
    SourceWriter,
)
from .source_types import SOURCE_REGISTRY, AccessResult
from .sources import SkillSourceReadFailure


async def validate_source(
    source: SkillSourceDefinition, checker: SkillSourceAccessChecker
) -> Literal[True] | SkillSourceReadFailure:
    return await SOURCE_REGISTRY.verify_access(source, checker)


type SaveResult[Saved] = Saved | SkillSourceConfigurationFailure | SkillSourceReadFailure


@dataclass(frozen=True, slots=True)
class SourceManagement[Definition: SourceDefinition, Saved: SavedSource, Checker]:
    store: SourceWriter[Definition, Saved]
    checker: Checker
    validate: Callable[[Definition, Checker], Awaitable[AccessResult]]

    async def create(self, source: Definition) -> SaveResult[Saved]:
        access = await self.validate(source, self.checker)
        if access is not True:
            return access
        return await self.store.create(source)

    async def replace(
        self, source_id: UUID, expected_version: int, source: Definition
    ) -> SaveResult[Saved] | SkillSourceVersionConflict:
        current = await self.store.get(source_id)
        if isinstance(current, SkillSourceConfigurationFailure):
            return current
        if current.configuration_version != expected_version:
            return SkillSourceVersionConflict(
                current_configuration_version=current.configuration_version
            )
        if current.source.type != source.type:
            return SkillSourceConfigurationFailure.TYPE_CHANGE
        access = await self.validate(source, self.checker)
        if access is not True:
            return access
        return await self.store.replace(source_id, expected_version, source)


SkillSourceManagement = SourceManagement[
    SkillSourceDefinition, ConfiguredSkillSource, SkillSourceAccessChecker
]
