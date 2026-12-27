from hashlib import sha256
from itertools import islice
from typing import Literal
from uuid import UUID

from pydantic import Field

from umbod.core.groups.models import GroupInstanceId
from umbod.core.skills.grant_catalogue import (
    PublishedSkillMetadata,
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueItem,
    SkillGrantCatalogueReader,
)

from ..models import AdministratorModel


class PublishedSkillSearch(AdministratorModel):
    group_id: str | None = Field(default=None, pattern=r"\S", description="Exact registered group ID for explicit grant flags.")
    source_id: UUID | None = Field(default=None, description="Only include skills from this source UUID.")
    query: str = Field(default="", max_length=200, description="Case-insensitive substring of the skill name or description.")
    limit: int = Field(default=20, strict=True, ge=1, le=100, description="Maximum number of skills per page.")
    cursor: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$", description="Previous next_cursor with the same filters.")


class PublishedSkillPage(AdministratorModel):
    items: tuple[PublishedSkillMetadata, ...]
    next_cursor: str


class GroupSkillPage(AdministratorModel):
    group_id: str
    items: tuple[SkillGrantCatalogueItem, ...]
    next_cursor: str


class RegisteredGroupSkillPage(GroupSkillPage):
    instance_id: GroupInstanceId


type SkillSearchResult = PublishedSkillPage | RegisteredGroupSkillPage | SkillGrantCatalogueFailure | Literal["invalid_cursor"]


def _page[T: PublishedSkillMetadata](
    items: tuple[T, ...], search: PublishedSkillSearch, registration: str,
) -> tuple[tuple[T, ...], str] | Literal["invalid_cursor"]:
    term = search.query.strip().casefold()
    matches = (
        item for item in items
        if (search.source_id is None or item.source_id == search.source_id)
        and (term in item.name.casefold() or term in item.description.casefold())
    )
    scope = search.model_dump_json(include={"group_id", "source_id", "query"})

    def cursor(item: T) -> str:
        return sha256(f"{scope}:{registration}:{item.source_id}:{item.name}".encode()).hexdigest()

    if search.cursor and not any(cursor(item) == search.cursor for item in matches):
        return "invalid_cursor"
    page = tuple(islice(matches, search.limit + 1))
    if len(page) <= search.limit:
        return page, ""
    return page[:-1], cursor(page[-2])


async def search_published_skills(reader: SkillGrantCatalogueReader, search: PublishedSkillSearch) -> SkillSearchResult:
    if search.group_id is None:
        published = await reader.list_published()
        if isinstance(published, SkillGrantCatalogueFailure):
            return published
        page = _page(published, search, "")
        if page == "invalid_cursor":
            return page
        return PublishedSkillPage(items=page[0], next_cursor=page[1])
    catalogue = await reader.list_for_group(search.group_id)
    if isinstance(catalogue, SkillGrantCatalogueFailure):
        return catalogue
    assigned = _page(catalogue.items, search, catalogue.group_instance_id)
    if assigned == "invalid_cursor":
        return assigned
    return RegisteredGroupSkillPage(
        group_id=catalogue.group_id, instance_id=catalogue.group_instance_id, items=assigned[0], next_cursor=assigned[1],
    )
