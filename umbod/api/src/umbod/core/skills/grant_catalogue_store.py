from collections.abc import Sequence
from itertools import batched
from typing import cast
from uuid import UUID

from pydantic import field_validator

from umbod.core.persistence import (
    AllFields,
    Database,
    Field,
    Fields,
    NoFilter,
    OneOf,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    Unordered,
)
from umbod.proxies import Model

from .grant_catalogue import (
    PublishedSkillMetadata,
    SkillGrantCatalogue,
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueItem,
    SkillGrantCatalogueReader,
)
from .grant_reader import resolve_skill_group_grant_reader
from .schema import (
    SKILL_SOURCE_DEFINITION,
    SKILL_SOURCE_ID,
    SKILL_SOURCE_TABLE,
    SkillSourceRow,
    StoredSkillSourceDefinition,
)
from .snapshot_schema import PUBLISHED_SKILL_SNAPSHOT_TABLE


class _SourceDefinition(Model):
    id: str
    definition: StoredSkillSourceDefinition

    @field_validator("id")
    @classmethod
    def validate_source_id(cls, source_id: str) -> str:
        if str(UUID(source_id)) != source_id:
            raise ValueError("Skill sources require canonical UUID text")
        return source_id


_SOURCE_DEFINITIONS = Fields(
    _SourceDefinition,
    (
        cast(Field[SkillSourceRow, object], SKILL_SOURCE_ID),
        cast(Field[SkillSourceRow, object], SKILL_SOURCE_DEFINITION),
    ),
)


async def _read_sources(
    session: ReadSession, source_ids: tuple[str, ...]
) -> Sequence[_SourceDefinition]:
    sources: list[_SourceDefinition] = []
    for batch in batched(source_ids, 200):
        sources.extend(
            await session.find_many(
                SKILL_SOURCE_TABLE,
                Query(OneOf(SKILL_SOURCE_ID, batch), _SOURCE_DEFINITIONS, Unordered()),
            )
        )
    return sources


async def _published_metadata(
    session: ReadSession,
) -> tuple[PublishedSkillMetadata, ...] | SkillGrantCatalogueFailure:
    publications = await session.find_many(
        PUBLISHED_SKILL_SNAPSHOT_TABLE,
        Query(NoFilter(), AllFields(), Unordered()),
    )
    snapshots = {row.source_id: row.snapshot for row in publications}
    sources = await _read_sources(session, tuple(sorted(snapshots)))
    if len(sources) != len(snapshots):
        return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE
    return tuple(
        PublishedSkillMetadata(
            source_id=UUID(source.id),
            source_label=source.definition.root.name,
            name=skill.name,
            description=skill.description,
        )
        for source in sorted(sources, key=lambda source: source.id)
        for skill in sorted(snapshots[source.id].skills, key=lambda skill: skill.name)
    )


class DatabaseSkillGrantCatalogueReader(SkillGrantCatalogueReader):
    def __init__(self, database: Database) -> None:
        self._database = database

    async def list_published(self) -> tuple[PublishedSkillMetadata, ...] | SkillGrantCatalogueFailure:
        try:
            async with self._database.read_session() as session:
                return await _published_metadata(session)
        except PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError:
            return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE

    async def list_for_group(
        self, group_id: str
    ) -> SkillGrantCatalogue | SkillGrantCatalogueFailure:
        try:
            async with self._database.read_session() as session:
                resolved = await resolve_skill_group_grant_reader(session, group_id)
                if resolved is None:
                    return SkillGrantCatalogueFailure.GROUP_NOT_FOUND
                group, grant_reader = resolved
                grants = await grant_reader.list_for_group(group.instance_id)
                published = await _published_metadata(session)
        except (
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE
        if isinstance(published, SkillGrantCatalogueFailure):
            return published
        granted = frozenset(
            (str(grant.resource.source_id), grant.resource.name) for grant in grants
        )
        items = tuple(
            SkillGrantCatalogueItem(**skill.model_dump(), granted=(str(skill.source_id), skill.name) in granted)
            for skill in published
        )
        if sum(item.granted for item in items) != len(granted):
            return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE
        return SkillGrantCatalogue(
            group_id=group.group_id, group_instance_id=group.instance_id, items=items
        )
