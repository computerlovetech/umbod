from typing import Any
from uuid import uuid4

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator
from mcp.types import Tool

from tests.support.skill_grant_persistence import preview_skills, publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import descriptor_snapshot as descriptor_snapshot
from .test_application import descriptors as descriptors
from .test_grants import verified_identity as verified_identity
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)


GROUP = " Team "
OPERATION = "list_published_skills"


async def _catalogue(client: Client[Any], **filters: object) -> dict[str, Any]:
    result = await client.call_tool("admin_discover", {"request": {"operation": OPERATION, **filters}})
    assert result.structured_content is not None
    return result.structured_content["result"]["result"]


async def _publish(database: Database) -> None:
    store = DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY)
    source = await configure_skill_source(database)
    await publish_skills(store, source, "private-content", "triage", "review")
    await preview_skills(store, source, "pending-content", "draft")


@pytest.mark.asyncio
async def test_catalogue_pages_only_approved_metadata_without_grants(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_publish) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        first = await _catalogue(client, query=" InSTRuctioNS ", limit=1)
        item, = first["items"]
        assert set(item) == {"source_id", "source_label", "name", "description"}
        assert item["name"] == "review"
        assert first["next_cursor"]
        second = await _catalogue(client, query=" InSTRuctioNS ", cursor=first["next_cursor"])
        assert second == {"items": [{**item, "name": "triage"}], "next_cursor": ""}
        assert await _catalogue(client, source_id=item["source_id"], query="VIEW") == {"items": [item], "next_cursor": ""}
        assert await _catalogue(client, source_id=str(uuid4())) == {"items": [], "next_cursor": ""}
        rejected = await client.call_tool("admin_discover", {"request": {
            "operation": OPERATION, "query": "review", "cursor": first["next_cursor"],
        }}, raise_on_error=False)
        assert rejected.is_error and rejected.meta is not None
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "invalid_cursor"


async def _group_catalogue(database: Database) -> None:
    await register_skill_group(database, GROUP)
    await _publish(database)


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_group_discovery_supplies_exact_grant_target_and_registration(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_group_catalogue) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        before = await _catalogue(client, group_id=GROUP, query="review")
        item, = before["items"]
        assert item["granted"] is False
        assert before["group_id"] == GROUP
        resource = {"kind": "skill", "source_id": item["source_id"], "name": item["name"]}
        await client.call_tool("admin_apply", {"request": {
            "operation": "patch_group_grant", "group_id": before["group_id"], "instance_id": before["instance_id"],
            "patch": {"operation": "grant", "resource": resource, "action": "use"},
        }})
        after = await _catalogue(client, group_id=GROUP, query="review")
        assert after == {**before, "items": [{**item, "granted": True}]}
        assert "granted" not in (await _catalogue(client))["items"][0]


@pytest.mark.asyncio
async def test_local_group_discovery_withholds_registration_and_rejects_unknown_group(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_group_catalogue) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        page = await _catalogue(client, group_id=GROUP)
        assert "instance_id" not in page
        assert [item["granted"] for item in page["items"]] == [False, False]
        missing = await client.call_tool("admin_discover", {"request": {
            "operation": OPERATION, "group_id": GROUP.strip(),
        }}, raise_on_error=False)
        assert missing.is_error and missing.meta is not None
        assert missing.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_not_found"


def test_skill_discovery_schema_limits_and_guidance(descriptors: dict[str, Tool]) -> None:
    descriptor = descriptors["admin_discover"]
    assert descriptor.description and "untrusted data" in descriptor.description
    validator = Draft202012Validator(descriptor.input_schema)
    for invalid in ({"limit": 0}, {"limit": 101}, {"group_id": " "}, {"cursor": "bad"}, {"query": "x" * 201}):
        assert not validator.is_valid({"request": {"operation": OPERATION, **invalid}})
