from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from pydantic import ConfigDict, JsonValue

from umbod.core.group_grants import GrantResource
from umbod.core.groups.models import GroupInstance
from umbod.proxies import Model

from .models import SkillName


class SkillResource(GrantResource):
    kind: Literal["skill"]
    source_id: UUID
    name: SkillName

    @property
    def storage_scope(self) -> str:
        return str(self.source_id)

    def reference(self) -> "SkillRef":
        return SkillRef(source_id=self.source_id, name=self.name)

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"source_id": str(self.source_id), "name": self.name}


SkillAction = Literal["use"]


class SkillRef(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")

    source_id: UUID
    name: SkillName

    def as_resource(self) -> SkillResource:
        return SkillResource(kind="skill", source_id=self.source_id, name=self.name)


class SkillGrantFailure(StrEnum):
    GROUP_NOT_FOUND = "group_not_found"
    SKILL_NOT_PUBLISHED = "skill_not_published"
    PUBLICATION_NOT_CURRENT = "publication_not_current"
    STORAGE_UNAVAILABLE = "storage_unavailable"


class SkillGrantService(Protocol):
    async def grant(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure: ...

    async def revoke(
        self, group: GroupInstance, skill: SkillRef
    ) -> Literal[True] | SkillGrantFailure: ...

    async def list_for_group(
        self, group: GroupInstance
    ) -> tuple[SkillRef, ...] | SkillGrantFailure: ...
