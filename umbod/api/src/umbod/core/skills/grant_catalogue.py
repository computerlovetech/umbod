from enum import StrEnum
from typing import Protocol
from uuid import UUID

from umbod.core.groups.models import GroupInstanceId
from umbod.proxies import Model

from .configuration import SourceName
from .models import SkillDescription, SkillName


class PublishedSkillMetadata(Model):
    source_id: UUID
    source_label: SourceName
    name: SkillName
    description: SkillDescription


class SkillGrantCatalogueItem(PublishedSkillMetadata):
    granted: bool


class SkillGrantCatalogue(Model):
    group_id: str
    group_instance_id: GroupInstanceId
    items: tuple[SkillGrantCatalogueItem, ...]


class SkillGrantCatalogueFailure(StrEnum):
    GROUP_NOT_FOUND = "group_not_found"
    STORAGE_UNAVAILABLE = "skill_group_permissions_unavailable"


class SkillGrantCatalogueReader(Protocol):
    async def list_published(self) -> tuple[PublishedSkillMetadata, ...] | SkillGrantCatalogueFailure: ...

    async def list_for_group(
        self, group_id: str
    ) -> SkillGrantCatalogue | SkillGrantCatalogueFailure: ...
