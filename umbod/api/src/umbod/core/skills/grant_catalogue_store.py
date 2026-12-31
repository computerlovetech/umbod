from collections.abc import Sequence
from dataclasses import dataclass
from itertools import batched
from typing import Literal
from uuid import UUID

from pydantic import field_validator

from umbod.core.group_grants import GroupGrantTarget
from umbod.core.group_grants.registry import GrantTargetRegistry
from umbod.core.group_grants.sources import GrantTargetNotFound
from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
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

from .grant_catalogue import (
    PublishedSkillMetadata,
    SkillGrantCatalogue,
    SkillGrantCatalogueFailure,
    SkillGrantCatalogueItem,
    SkillGrantCatalogueReader,
)
from .grant_reader import read_skill_refs
from .grants import SkillGrantFailure, SkillRef
from .schema import (
    SKILL_SOURCE_DEFINITION_FIELDS,
    SKILL_SOURCE_ID,
    SKILL_SOURCE_TABLE,
    SkillSourceRow,
)
from .snapshot_schema import PUBLISHED_SKILL_SNAPSHOT_TABLE, PublishedSkillSnapshotRow


class _SourceDefinition(SkillSourceRow):
    @field_validator("id")
    @classmethod
    def validate_source_id(cls, source_id: str) -> str:
        if str(UUID(source_id)) != source_id:
            raise ValueError("Skill sources require canonical UUID text")
        return source_id


_SOURCE_DEFINITIONS = Fields(_SourceDefinition, SKILL_SOURCE_DEFINITION_FIELDS)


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


@dataclass(frozen=True, slots=True)
class PublishedCatalogue:
    items: tuple[PublishedSkillMetadata, ...]
    versions: tuple[tuple[str, int, int, int], ...]

    @property
    def references(self) -> frozenset[SkillRef]:
        return frozenset(
            SkillRef(source_id=item.source_id, name=item.name) for item in self.items
        )

    def validate_additions(
        self, additions: frozenset[SkillRef]
    ) -> Literal[True] | SkillGrantFailure:
        if not additions <= self.references:
            return SkillGrantFailure.SKILL_NOT_PUBLISHED
        stale = {
            source
            for source, current, approved, _ in self.versions
            if current != approved
        }
        if any(str(ref.source_id) in stale for ref in additions):
            return SkillGrantFailure.PUBLICATION_NOT_CURRENT
        return True


async def read_published_catalogue(
    session: ReadSession,
    selection: NoFilter[PublishedSkillSnapshotRow]
    | Equals[PublishedSkillSnapshotRow, str],
) -> PublishedCatalogue:
    publications = await session.find_many(
        PUBLISHED_SKILL_SNAPSHOT_TABLE,
        Query(selection, AllFields(), Unordered()),
    )
    snapshots = {row.source_id: row for row in publications}
    sources = sorted(
        await _read_sources(session, tuple(sorted(snapshots))),
        key=lambda source: source.id,
    )
    if len(sources) != len(snapshots):
        raise PersistenceOperationError("Published skill source missing")
    items = tuple(
        PublishedSkillMetadata(
            source_id=UUID(source.id),
            source_label=source.definition.root.name,
            name=skill.name,
            description=skill.description,
        )
        for source in sources
        for skill in sorted(
            snapshots[source.id].snapshot.skills, key=lambda skill: skill.name
        )
    )
    versions = tuple(
        (
            source.id,
            source.configuration_version,
            snapshots[source.id].configuration_version,
            snapshots[source.id].publication_version,
        )
        for source in sources
    )
    return PublishedCatalogue(items, versions)


class DatabaseSkillGrantCatalogueReader(SkillGrantCatalogueReader):
    def __init__(self, database: Database, *, registry: GrantTargetRegistry) -> None:
        self._database = database
        self._registry = registry

    async def list_published(
        self,
    ) -> tuple[PublishedSkillMetadata, ...] | SkillGrantCatalogueFailure:
        try:
            async with self._database.read_session() as session:
                return (await read_published_catalogue(session, NoFilter())).items
        except (
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE

    async def list_for_group(
        self, group_id: str
    ) -> SkillGrantCatalogue | SkillGrantCatalogueFailure:
        try:
            async with self._database.read_session() as session:
                group = await read_group_instance(session, group_id)
                if group is None:
                    return SkillGrantCatalogueFailure.GROUP_NOT_FOUND
                return await read_group_skill_catalogue(session, group, registry=self._registry)
        except GrantTargetNotFound:
            return SkillGrantCatalogueFailure.GROUP_NOT_FOUND
        except (
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
        ):
            return SkillGrantCatalogueFailure.STORAGE_UNAVAILABLE


async def read_group_skill_catalogue(
    session: ReadSession, group: GroupInstance, *, registry: GrantTargetRegistry,
) -> SkillGrantCatalogue:
    target = GroupGrantTarget(kind="group", instance_id=group.instance_id)
    granted = frozenset(await read_skill_refs(session, target, registry=registry))
    published = (await read_published_catalogue(session, NoFilter())).items
    items = tuple(
        SkillGrantCatalogueItem(
            **skill.model_dump(),
            granted=SkillRef(source_id=skill.source_id, name=skill.name) in granted,
        )
        for skill in published
    )
    if sum(item.granted for item in items) != len(granted):
        raise PersistenceOperationError("Skill grant without a published skill")
    return SkillGrantCatalogue(
        group_id=group.group_id, group_instance_id=group.instance_id, items=items
    )
