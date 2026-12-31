from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from tests.support.skill_snapshot_persistence import (
    configure_skill_source,
    skill_source_definition,
    skill_source_snapshot,
)
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.skills.configuration import ConfiguredSkillSource
from umbod.core.skills.github_app_ports import (
    GitHubAppCredentialsReader,
    GitHubSkillSourceGateway,
)
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.mcp.telemetry import McpTelemetryDependencies

COMMIT = "a" * 40


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    github = AsyncMock(spec=GitHubSkillSourceGateway)
    github.verify_access.return_value = True
    github.read_snapshot.return_value = skill_source_snapshot(COMMIT)

    @asynccontextmanager
    async def open_reader(
        connections: GitHubAppCredentialsReader,
    ) -> AsyncIterator[GitHubSkillSourceGateway]:
        yield github

    monkeypatch.setattr(
        "umbod.hosting.servers.administrator.open_github_skill_reader", open_reader
    )
    return github


@asynccontextmanager
async def skill_source_client(
    telemetry: McpTelemetryDependencies,
    *,
    administrator: bool = True,
) -> AsyncIterator[tuple[Client[Any], str]]:
    settings = application_settings(administrator=administrator)
    sources: list[ConfiguredSkillSource] = []

    async def provision(database: Database) -> None:
        initial = await configure_skill_source(database)
        updated = await DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY).replace(
            initial.id, 1, skill_source_definition("release")
        )
        assert isinstance(updated, ConfiguredSkillSource)
        sources.append(updated)

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        yield client, str(sources[0].id)
