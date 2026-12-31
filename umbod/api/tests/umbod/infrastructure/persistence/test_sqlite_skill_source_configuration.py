import asyncio
from pathlib import Path

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.skills.configuration import (
    ConfiguredSkillSource,
    GitHubAppRepositoryAccess,
    GitHubSourceConfig,
    GitHubSourceDefinition,
    SkillSourceVersionConflict,
)
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore


def _source(ref: str) -> GitHubSourceDefinition:
    return GitHubSourceDefinition(
        name="Umbod skills",
        type="github",
        config=GitHubSourceConfig(
            repository_url="https://github.com/computerlovetech/umbod",
            ref=ref,
            directory="skills/integrations",
            access=GitHubAppRepositoryAccess(type="github_app", connection_id="team"),
        ),
    )


@pytest.mark.asyncio
async def test_configuration_survives_reopening_a_sqlite_runtime(
    tmp_path: Path,
) -> None:
    path = tmp_path / "skills.sqlite"
    initial = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseSkillSourceConfigurationStore(initial.database, registry=DEFAULT_TARGET_REGISTRY)
        created = await store.create(_source("main"))
        assert isinstance(created, ConfiguredSkillSource)
        saved = await store.replace(
            created.id, created.configuration_version, _source("release")
        )
        assert isinstance(saved, ConfiguredSkillSource)
    finally:
        await initial.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        store = DatabaseSkillSourceConfigurationStore(reopened.database, registry=DEFAULT_TARGET_REGISTRY)
        assert await store.get(saved.id) == saved
        assert await store.list_sources() == (saved,)
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_only_one_concurrent_replacement_wins_across_connections(
    tmp_path: Path,
) -> None:
    path = tmp_path / "skills.sqlite"
    first = await prepared_sqlite_runtime(path)
    try:
        second = await prepared_sqlite_runtime(path)
        try:
            first_store = DatabaseSkillSourceConfigurationStore(first.database, registry=DEFAULT_TARGET_REGISTRY)
            second_store = DatabaseSkillSourceConfigurationStore(second.database, registry=DEFAULT_TARGET_REGISTRY)
            created = await first_store.create(_source("main"))
            assert isinstance(created, ConfiguredSkillSource)

            results = await asyncio.gather(
                first_store.replace(created.id, 1, _source("first")),
                second_store.replace(created.id, 1, _source("second")),
            )

            winners = [
                result
                for result in results
                if isinstance(result, ConfiguredSkillSource)
            ]
            assert len(winners) == 1
            assert winners[0].configuration_version == 2
            assert (
                SkillSourceVersionConflict(current_configuration_version=2) in results
            )
            assert await second_store.get(created.id) == winners[0]
        finally:
            await second.shutdown()
    finally:
        await first.shutdown()
