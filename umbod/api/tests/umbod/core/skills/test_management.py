from dataclasses import dataclass, replace
from typing import Literal, Never
from uuid import UUID, uuid4

import pytest
from pydantic import ConfigDict, Field

from tests.support.skill_snapshot_persistence import skill_source_definition
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    GitHubSourceConfig,
    GitHubSourceDefinition,
    SkillSourceConfigurationFailure,
    SkillSourceVersionConflict,
)
from umbod.core.skills.management import SourceManagement, validate_source
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.core.skills.source_types import (
    GITHUB_SOURCE,
    SKILL_SOURCE_TYPES,
    AccessResult,
    BoundedStringSchema,
    Descriptor,
    ObjectSchema,
    SourceRegistration,
    SourceRegistry,
    SourceType,
)
from umbod.core.skills.sources import SkillSourceReadFailure
from umbod.proxies import Model


class CatalogueConfig(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")
    collection: str = Field(min_length=1, max_length=50)


class CatalogueDefinition(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["catalogue"]
    name: str
    config: CatalogueConfig


class CatalogueProperties(Descriptor):
    collection: BoundedStringSchema


class CatalogueChecker:
    def __init__(self) -> None:
        self.checked: list[str] = []
        self.result: AccessResult = True

    async def verify_access(self, config: GitHubSourceConfig) -> Never:
        raise AssertionError("Catalogue access must not use the GitHub checker")

    async def check_collection(self, collection: str) -> AccessResult:
        self.checked.append(collection)
        return self.result


async def _verify_catalogue(source: CatalogueDefinition, checker: CatalogueChecker) -> AccessResult:
    return await checker.check_collection(source.config.collection)


def _collection(source: CatalogueDefinition) -> str:
    return source.config.collection


_CATALOGUE = SourceRegistration(
    descriptor=SourceType[CatalogueProperties](
        type="catalogue",
        supported_operations=("validate", "create", "replace"),
        configuration_schema=ObjectSchema[CatalogueProperties](
            type="object",
            additional_properties=False,
            required=("collection",),
            properties=CatalogueProperties(
                collection=BoundedStringSchema(type="string", min_length=1, max_length=50)
            ),
        ),
    ),
    definition=CatalogueDefinition,
    verify=_verify_catalogue,
    grant_selector=_collection,
)
_REGISTRY = SourceRegistry(registrations=(GITHUB_SOURCE, _CATALOGUE))
_SOURCE = CatalogueDefinition(
    type="catalogue", name="Team", config=CatalogueConfig(collection="alpha")
)


@dataclass(frozen=True)
class SavedCatalogue:
    source: CatalogueDefinition
    configuration_version: int


class CatalogueWriter:
    def __init__(self) -> None:
        self.id = uuid4()
        self.writes: list[SavedCatalogue] = []

    async def create(self, source: CatalogueDefinition) -> SavedCatalogue:
        saved = SavedCatalogue(source, 1)
        self.writes.append(saved)
        return saved

    async def get(self, source_id: UUID) -> SavedCatalogue | SkillSourceConfigurationFailure:
        if source_id != self.id or not self.writes:
            return SkillSourceConfigurationFailure.NOT_FOUND
        return self.writes[-1]

    async def replace(
        self, source_id: UUID, expected_version: int, source: CatalogueDefinition
    ) -> SavedCatalogue:
        assert source_id == self.id and expected_version == self.writes[-1].configuration_version
        saved = SavedCatalogue(source, expected_version + 1)
        self.writes.append(saved)
        return saved


def test_discovery_projects_only_the_registered_descriptors() -> None:
    assert _REGISTRY.descriptors == (GITHUB_SOURCE.descriptor, _CATALOGUE.descriptor)
    assert SKILL_SOURCE_TYPES.items == (GITHUB_SOURCE.descriptor,)


def test_duplicate_registration_is_rejected() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        SourceRegistry(registrations=(_CATALOGUE, _CATALOGUE))


def test_descriptor_must_match_definition_discriminator() -> None:
    with pytest.raises(ValueError, match="definition type"):
        replace(_CATALOGUE, descriptor=GITHUB_SOURCE.descriptor)


def test_descriptor_must_match_configuration_fields() -> None:
    descriptor = _CATALOGUE.descriptor.model_copy(
        update={"configuration_schema": GITHUB_SOURCE.descriptor.configuration_schema}
    )
    with pytest.raises(ValueError, match="configuration fields"):
        replace(_CATALOGUE, descriptor=descriptor)


@pytest.mark.asyncio
async def test_mismatched_definition_is_rejected_before_access() -> None:
    checker = CatalogueChecker()
    mismatched = GitHubSourceDefinition.model_construct(
        type="catalogue", name="Team", config=_SOURCE.config
    )
    assert await _REGISTRY.verify_access(mismatched, checker) == SkillSourceReadFailure.UNSUPPORTED_ACCESS
    assert checker.checked == []


@pytest.mark.asyncio
async def test_another_kind_uses_its_own_access_and_grant_selector() -> None:
    store = CatalogueWriter()
    checker = CatalogueChecker()
    management = SourceManagement(store, checker, _REGISTRY.verify_access)
    renamed = _SOURCE.model_copy(update={"name": "Other"})
    changed = renamed.model_copy(update={"config": CatalogueConfig(collection="beta")})

    assert await management.create(_SOURCE) == SavedCatalogue(_SOURCE, 1)
    assert await management.replace(store.id, 1, changed) == SavedCatalogue(changed, 2)
    assert checker.checked == ["alpha", "beta"]
    assert not _REGISTRY.invalidates_grants(_SOURCE, renamed)
    assert _REGISTRY.invalidates_grants(_SOURCE, changed)


@pytest.mark.asyncio
async def test_stale_version_skips_access_and_write() -> None:
    store = CatalogueWriter()
    original = await store.create(_SOURCE)
    checker = CatalogueChecker()
    management = SourceManagement(store, checker, _REGISTRY.verify_access)

    result = await management.replace(store.id, 2, _SOURCE)

    assert result == SkillSourceVersionConflict(current_configuration_version=1)
    assert checker.checked == []
    assert store.writes == [original]


@pytest.mark.asyncio
async def test_replacement_does_not_overwrite_a_change_during_access_verification(database: Database) -> None:
    store = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
    original = await store.create(skill_source_definition("main"))
    assert isinstance(original, ConfiguredSkillSource)
    winner = skill_source_definition("winner")

    class ConcurrentWriter:
        async def verify_access(self, config: GitHubSourceConfig) -> Literal[True]:
            await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(original.id, 1, winner)
            return True

    management = SourceManagement(store, ConcurrentWriter(), validate_source)
    result = await management.replace(original.id, 1, skill_source_definition("loser"))

    assert result == SkillSourceVersionConflict(current_configuration_version=2)
    assert await store.get(original.id) == ConfiguredSkillSource(id=original.id, source=winner, configuration_version=2)


@pytest.mark.asyncio
async def test_failed_access_blocks_creation_and_replacement() -> None:
    store = CatalogueWriter()
    checker = CatalogueChecker()
    checker.result = SkillSourceReadFailure.ACCESS_DENIED
    management = SourceManagement(store, checker, _REGISTRY.verify_access)

    assert await management.create(_SOURCE) == SkillSourceReadFailure.ACCESS_DENIED
    assert store.writes == []
    original = await store.create(_SOURCE)
    assert await management.replace(store.id, 1, _SOURCE) == SkillSourceReadFailure.ACCESS_DENIED
    assert store.writes == [original]
