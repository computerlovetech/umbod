import json
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastmcp import Client

from tests.support.skill_snapshot_persistence import skill_source_definition
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.skills.configuration import ConfiguredSkillSource, SkillSourceConfigurationFailure
from umbod.core.skills.github_app_connections import GitHubAppConnection, GitHubAppConnectionFailure
from umbod.core.skills.github_app_store import DatabaseGitHubAppConnections
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.source_types import SKILL_SOURCE_TYPES
from umbod.core.skills.sources import SkillImportConflict
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_grants import verified_identity as verified_identity
from tests.umbod.mcp.administrator.application_support import (
    administrator_client,
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)
from tests.umbod.mcp.administrator.skill_source_support import COMMIT, reader as reader, skill_source_client


TYPES = {"operation": "list_skill_source_types"}
SOURCES = {"operation": "list_skill_sources"}


def _read(source_id: str) -> dict[str, object]:
    return {"operation": "read_skill_source", "source_id": source_id}


def _preview(source_id: str, version: int = 2) -> dict[str, object]:
    return {"operation": "preview_skill_source", "source_id": source_id, "expected_configuration_version": version}


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_discovery_pages_stored_source_summaries_without_configuration(
    telemetry: McpTelemetryDependencies, reader: AsyncMock,
) -> None:
    settings = application_settings()
    expected: dict[str, dict[str, object]] = {}

    async def provision(database: Database) -> None:
        store = DatabaseSkillSourceConfigurationStore(database, registry=DEFAULT_TARGET_REGISTRY)
        for index in range(21):
            name = f"Source {index}"
            source = await store.create(skill_source_definition("main").model_copy(update={"name": name}))
            assert isinstance(source, ConfiguredSkillSource)
            expected[str(source.id)] = {"id": str(source.id), "name": name, "type": "github", "configuration_version": 1}

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        types = await client.call_tool("admin_discover", {"request": TYPES})
        assert types.structured_content["result"]["result"] == SKILL_SOURCE_TYPES.model_dump(mode="json", by_alias=True)
        first = await client.call_tool("admin_discover", {"request": SOURCES})
        second = await client.call_tool("admin_discover", {"request": {**SOURCES, "offset": 1, "limit": 1}})
        all_sources = await client.call_tool("admin_discover", {"request": {**SOURCES, "offset": 0, "limit": 100}})
        items = all_sources.structured_content["result"]["result"]["items"]
        assert len(items) == 21
        assert {item["id"]: item for item in items} == expected
        for response, page in ((first, items[:20]), (second, items[1:2])):
            result = response.structured_content["result"]["result"]
            assert result["total"] == 21
            assert result["items"] == page
            assert "github.com/owner" not in repr(response)
            assert "connection_id" not in repr(response)
    reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_preview_reads_saved_configuration_and_returns_only_diff_metadata_without_publishing(
    telemetry: McpTelemetryDependencies, reader: AsyncMock,
) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        before = await client.call_tool("admin_inspect", {"request": _read(source_id)})
        definition = skill_source_definition("release")
        assert before.structured_content["result"]["result"] == {
            "source": {**definition.model_dump(mode="json"), "id": source_id, "configuration_version": 2},
            "sync": {"configuration_version": 2, "published": {"kind": "unpublished"}},
        }
        reader.read_snapshot.assert_not_awaited()
        preview = await client.call_tool("admin_apply", {"request": _preview(source_id)})
        reader.read_snapshot.assert_awaited_once_with(definition.config)
        result = preview.structured_content["result"]["result"]
        assert result == {
            "candidate_id": str(UUID(result["candidate_id"])), "commit_id": COMMIT,
            "configuration_version": 2, "publication_version": 0, "checked_at": result["checked_at"],
            "skill_count": 1, "diff": {"added": ["triage"], "changed": [], "removed": []},
        }
        assert datetime.fromisoformat(result["checked_at"]).tzinfo is not None
        after = await client.call_tool("admin_inspect", {"request": _read(source_id)})
        assert after.structured_content == before.structured_content
        published = await client.call_tool("admin_discover", {"request": {"operation": "list_published_skills"}})
        assert published.structured_content["result"]["result"]["items"] == []
        for private in ("Triage new issues.", "labels.bin", "skill_md", "github.com/owner", "connection_id"):
            assert private not in repr(preview)


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_missing_and_stale_sources_are_rejected_before_github_access(
    telemetry: McpTelemetryDependencies, reader: AsyncMock,
) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        missing = str(uuid4())
        for tool, request, code in (
            ("admin_inspect", _read(missing), "skill_source_not_found"),
            ("admin_apply", _preview(missing), "skill_source_not_found"),
            ("admin_apply", _preview(source_id, 1), "stale_preview"),
        ):
            rejected = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            assert rejected.is_error and rejected.structured_content is None
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == code
            assert "github.com/owner" not in repr(rejected)
    reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_preview_sanitizes_unexpected_reader_diagnostics(telemetry: McpTelemetryDependencies, reader: AsyncMock) -> None:
    reader.read_snapshot.side_effect = RuntimeError("private GitHub diagnostic")
    async with skill_source_client(telemetry) as (client, source_id):
        failed = await client.call_tool("admin_apply", {"request": _preview(source_id)}, raise_on_error=False)
    reader.read_snapshot.assert_awaited_once()
    assert failed.is_error and failed.structured_content is None
    assert "private GitHub diagnostic" not in repr(failed)
    assert "github.com/owner" not in repr(failed)


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_invalid_source_requests_cannot_override_stored_configuration_or_trigger_reads(
    telemetry: McpTelemetryDependencies, reader: AsyncMock,
) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        for tool, request in (
            ("admin_discover", {**SOURCES, "offset": -1}),
            ("admin_discover", {**SOURCES, "limit": 0}),
            ("admin_discover", {**SOURCES, "limit": 101}),
            ("admin_inspect", _read("not-a-uuid")),
            ("admin_apply", _preview("not-a-uuid")),
            ("admin_apply", _preview(source_id, 0)),
            ("admin_apply", {"operation": "preview_skill_source", "source_id": source_id}),
            ("admin_apply", {**_preview(source_id), "config": {"repository_url": "https://private.invalid"}}),
        ):
            rejected = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            assert rejected.is_error
            assert "private.invalid" not in repr(rejected)
    reader.read_snapshot.assert_not_awaited()


async def _assert_denied(client: Client[Any], source_id: str, *, unverified: bool) -> None:
    for tool, request in (
        ("admin_discover", TYPES), ("admin_discover", SOURCES),
        ("admin_discover", {"operation": "list_github_app_connections"}),
        ("admin_inspect", {"operation": "validate_skill_source", "source": skill_source_definition("main").model_dump()}),
        ("admin_apply", {"operation": "publish_skill_source", "source_id": source_id, "candidate_id": str(uuid4())}),
        ("admin_apply", {**_preview(source_id), "operation": "delete_skill_source"}),
        ("admin_inspect", _read(source_id)), ("admin_apply", _preview(source_id)),
        ("admin_inspect", {"operation": "read_skill_source_setup", "setup_id": str(uuid4())}),
        ("admin_inspect", {"operation": "read_skill_source_setup", "idempotency_key": str(uuid4())}),
        ("admin_apply", {"operation": "prepare_skill_source_setup", "idempotency_key": str(uuid4()), "proposal": {
            "action": "create", "source": skill_source_definition("main").model_dump(),
        }}),
    ):
        denied = await client.call_tool(tool, {"request": request}, raise_on_error=False)
        assert denied.is_error and denied.structured_content is None
        assert "Team skills" not in repr(denied) and "github.com/owner" not in repr(denied)
        if unverified:
            assert denied.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "verified_administrator_required"


@pytest.mark.asyncio
async def test_unverified_administrator_cannot_manage_sources(telemetry: McpTelemetryDependencies, reader: AsyncMock) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        await _assert_denied(client, source_id, unverified=True)
    reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_verified_non_administrator_cannot_manage_sources(telemetry: McpTelemetryDependencies, reader: AsyncMock) -> None:
    async with skill_source_client(telemetry, administrator=False) as (client, source_id):
        await _assert_denied(client, source_id, unverified=False)
    reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_storage_recovery_distinguishes_reads_from_uncertain_preview_writes(
    telemetry: McpTelemetryDependencies, reader: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        monkeypatch.setattr(DatabaseSkillSourceConfigurationStore, "list_sources", AsyncMock(return_value=SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE))
        monkeypatch.setattr(DatabaseSkillSnapshotStore, "stage_candidate_if_current", AsyncMock(return_value=SkillImportConflict.STORAGE_UNAVAILABLE))
        preview = await client.call_tool("admin_apply", {"request": _preview(source_id)}, raise_on_error=False)
        reader.read_snapshot.assert_awaited_once()
        guidance = preview.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert "pending candidate" in guidance["error"]["message"]
        monkeypatch.setattr(DatabaseSkillSnapshotStore, "read_source_state", AsyncMock(return_value=SkillImportConflict.STORAGE_UNAVAILABLE))
        for tool, request in (("admin_discover", SOURCES), ("admin_inspect", _read(source_id))):
            failed = await client.call_tool(tool, {"request": request}, raise_on_error=False)
            guidance = failed.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["recovery"]["retry"] == "after_backoff"
            assert "pending candidate" not in guidance["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_publish_requires_exact_pending_candidate_and_does_not_refetch(
    telemetry: McpTelemetryDependencies, reader: AsyncMock,
) -> None:
    async with skill_source_client(telemetry) as (client, source_id):
        first = await client.call_tool("admin_apply", {"request": _preview(source_id)})
        reader.read_snapshot.assert_awaited_once()
        reader.read_snapshot.reset_mock()
        second = await client.call_tool("admin_apply", {"request": _preview(source_id)})
        reader.read_snapshot.assert_awaited_once()
        reader.read_snapshot.reset_mock()
        publish = {"operation": "publish_skill_source", "source_id": source_id, "candidate_id": second.structured_content["result"]["result"]["candidate_id"]}
        for stale in ({**publish, "candidate_id": first.structured_content["result"]["result"]["candidate_id"]}, {**publish, "source_id": str(uuid4())}):
            failed = await client.call_tool("admin_apply", {"request": stale}, raise_on_error=False)
            assert failed.is_error
            reader.read_snapshot.assert_not_awaited()
        result = await client.call_tool("admin_apply", {"request": publish})
        reader.read_snapshot.assert_not_awaited()
        status = await client.call_tool("admin_inspect", {"request": _read(source_id)})
        reader.read_snapshot.assert_not_awaited()
        assert result.structured_content["result"]["result"] == status.structured_content["result"]["result"]["sync"]["published"] == {
            "kind": "published", "configuration_version": 2, "publication_version": 1, "commit_id": COMMIT, "skill_count": 1,
        }
        replay = await client.call_tool("admin_apply", {"request": publish}, raise_on_error=False)
        assert replay.is_error
        reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_validate_accepts_only_nonsecret_definitions_and_does_not_save(
    telemetry: McpTelemetryDependencies, reader: AsyncMock, subtests: pytest.Subtests,
) -> None:
    definition = skill_source_definition("new")
    source = definition.model_dump()
    config = source["config"]
    access = {**config["access"], "private_key": "private-probe"}
    credential_url = "https://private-probe@github.com/owner/private-repo-probe"
    cases: tuple[tuple[dict[str, object], str, str], ...] = (
        ({"type": "unregistered-private-probe"}, "request.source.type", "invalid_option"),
        ({"config": {**config, "access": access}}, "request.source.config.access", "undeclared_field"),
        ({"config": {**config, "repository_url": credential_url}}, "request.source.config.repository_url", "invalid_value"),
        ({"config": {**config, "token": "private-probe"}}, "request.source.config", "undeclared_field"),
    )
    request = {"operation": "validate_skill_source", "source": source}
    async with skill_source_client(telemetry) as (client, source_id):
        for change, field, reason in cases:
            with subtests.test(field=field):
                invalid = {**request, "source": {**source, **change}}
                failed = await client.call_tool("admin_inspect", {"request": invalid}, raise_on_error=False)
                assert failed.is_error
                content = [block.model_dump(mode="json") for block in failed.content]
                public = json.dumps([failed.meta, failed.structured_content, content])
                for marker in ("private-probe", "private-repo-probe", "private_key", "config.token", '"token"', r'\"token\"'):
                    assert marker not in public
                guidance = failed.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["error"]["code"] == "invalid_arguments"
                assert guidance["operation_state"] == "not_started"
                assert guidance["recovery"]["retry"] == "after_correction"
                issue, = guidance["error"]["issues"]
                assert issue["field"] == field
                assert issue["reason"] == reason
        reader.verify_access.assert_not_awaited()
        reader.read_snapshot.assert_not_awaited()
        result = await client.call_tool("admin_inspect", {"request": request})
        assert result.structured_content["result"]["result"] == {"accessible": True}
        reader.verify_access.assert_awaited_once_with(definition.config)
        listed = await client.call_tool("admin_discover", {"request": SOURCES})
        page = listed.structured_content["result"]["result"]
        assert page["total"] == 1
        assert [item["id"] for item in page["items"]] == [source_id]
        saved = await client.call_tool("admin_inspect", {"request": _read(source_id)})
        assert saved.structured_content["result"]["result"]["source"] == {
            **skill_source_definition("release").model_dump(mode="json"), "id": source_id, "configuration_version": 2,
        }
        reader.read_snapshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_connection_inventory_projects_identity_without_loading_credentials(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = GitHubAppConnection(id=uuid4(), name="Team", repository_url="https://github.com/owner/repo", repository_id=1, app_id=2, installation_id=3)
    credentials = AsyncMock()
    monkeypatch.setattr(DatabaseGitHubAppConnections, "list_connections", AsyncMock(return_value=(item,)))
    monkeypatch.setattr(DatabaseGitHubAppConnections, "credentials", credentials)
    async with administrator_client(telemetry) as client:
        result = await client.call_tool("admin_discover", {"request": {"operation": "list_github_app_connections"}})
        assert result.structured_content["result"]["result"] == [{"id": str(item.id), "name": item.name, "repository_url": item.repository_url}]
        credentials.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_connection_inventory_storage_failure_allows_backoff(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    unavailable = AsyncMock(return_value=GitHubAppConnectionFailure.STORAGE_UNAVAILABLE)
    monkeypatch.setattr(DatabaseGitHubAppConnections, "list_connections", unavailable)
    async with administrator_client(telemetry) as client:
        result = await client.call_tool("admin_discover", {"request": {"operation": "list_github_app_connections"}}, raise_on_error=False)
        assert result.is_error
        guidance = result.meta["computerlove.tech/umbod"]["guidance"]
        assert guidance["error"]["code"] == "github_app_connection_storage_unavailable"
        assert guidance["recovery"]["retry"] == "after_backoff"
