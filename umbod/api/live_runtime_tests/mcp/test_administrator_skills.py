import json
import os
import ssl
import subprocess
from base64 import b64decode
from collections.abc import Iterator
from contextlib import ExitStack
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.skills.client import SkillsClientExtension
from mcp.shared.exceptions import MCPError
from mcp_types import BlobResourceContents, TextResourceContents

from live_runtime_tests.support.deletion import assert_action_receipt, delete_group, delete_skill_source, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.group_target import group_target
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token

pytestmark = pytest.mark.live_signed_identity

_SOURCES = "/api/admin/skill-sources"
_CREATE_OFFLINE_SOURCE = r"""
import asyncio
import sys

from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.config import load_server_app_config
from umbod.core.skills import (
    GitSkillSource, PublishedSkillSnapshot, Skill, SkillFile, SkillImportPreview, SkillSourceSnapshot, SkillSync,
)
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.core.skills.configuration import ConfiguredSkillSource, GitHubSourceDefinition
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider


class OfflineReader:
    async def read_snapshot(self, source: GitSkillSource) -> SkillSourceSnapshot:
        skill = Skill(
            name="triage", description="Triage new issues.",
            skill_md=b"---\nname: triage\ndescription: Triage new issues.\n---\nRead the labels.",
            files=(SkillFile(path="data/labels.bin", content=b"\x00\xff"),),
        )
        return SkillSourceSnapshot(commit_id="approved", skills=(skill,))


async def create_source() -> None:
    source = GitHubSourceDefinition.model_validate_json(sys.stdin.read())
    config = load_server_app_config(".env")
    runtime = ConfiguredPersistenceRuntimeProvider(config.connector_store).create()
    try:
        await runtime.readiness.ensure_ready()
        store = DatabaseSkillSourceConfigurationStore(runtime.database, registry=DEFAULT_TARGET_REGISTRY)
        created = await store.create(source)
        if not isinstance(created, ConfiguredSkillSource):
            raise RuntimeError(created.value)
        if sys.argv[1] == "publish":
            sync = SkillSync(OfflineReader(), DatabaseSkillSnapshotStore(runtime.database, registry=DEFAULT_TARGET_REGISTRY))
            preview = await sync.prepare(str(created.id), created.configuration_version)
            assert isinstance(preview, SkillImportPreview)
            published = await sync.approve(str(created.id), preview.candidate_id)
            assert isinstance(published, PublishedSkillSnapshot)
    finally:
        await runtime.shutdown()


asyncio.run(create_source())
"""


@pytest.fixture
def administrator_token(runtime_endpoints: RuntimeEndpoints) -> str:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30
    ) as identity:
        return proxy_token(
            runtime_endpoints.admin_mcp_url, runtime_endpoints.bearer_token, identity
        )


type SourcePosition = tuple[dict[str, Any], int, int]


@pytest.fixture
def skill_source() -> Iterator[SourcePosition]:
    yield from _offline_source(publish=False)


@pytest.fixture
def published_source() -> Iterator[SourcePosition]:
    yield from _offline_source(publish=True)


def _offline_source(*, publish: bool) -> Iterator[SourcePosition]:
    name = f"Kind MCP skills {uuid4()}"
    definition = {
        "name": name,
        "type": "github",
        "config": {
            "repository_url": "https://github.com/umbod-kind-fixture/nonexistent-skills",
            "ref": "main",
            "directory": "skills",
            "access": {"type": "github_app", "connection_id": "unresolved-fixture"},
        },
    }
    headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30
    ) as rest:
        try:
            subprocess.run(
                [
                    "kubectl", "--context", os.environ["UMBOD_TEST_KUBE_CONTEXT"],
                    "exec", "-i", "deployment/umbod-core", "--container", "api",
                    "--", "python", "-c", _CREATE_OFFLINE_SOURCE, "publish" if publish else "empty",
                ],
                input=json.dumps(definition), text=True, check=True, timeout=30,
            )
            sources = rest.get(_SOURCES).raise_for_status().json()["items"]
            (source,) = (item for item in sources if item["name"] == name)
            yield source, sources.index(source), len(sources)
        finally:
            for item in rest.get(_SOURCES).raise_for_status().json()["items"]:
                if item["name"] == name:
                    delete_skill_source(rest, item["id"], item["configuration_version"])


def _remove_agent(api: httpx2.Client, path: str, credential_id: str) -> None:
    checked(api.delete(path), 204)
    checked(api.delete(f"{path}/credentials/{credential_id}"), 204)


@pytest.mark.asyncio
async def test_agent_skill_grants_take_effect_on_an_open_public_mcp_session(
    runtime_endpoints: RuntimeEndpoints, published_source: SourcePosition,
) -> None:
    source, _, _ = published_source
    ref = {"source_id": str(UUID(source["id"])), "name": "triage"}
    root = f"skill://{ref['source_id']}/triage"
    uri, asset = f"{root}/SKILL.md", f"{root}/data/labels.bin"
    agents = "/api/admin/tokens/agents"
    group = {"group_id": f"skills-agent-{uuid4().hex}"}
    with workspace_client(runtime_endpoints) as api, ExitStack() as cleanup:
        checked(api.post("/api/admin/groups", json=group), 204)
        cleanup.callback(delete_group, api, group["group_id"])
        target = group_target(api, group["group_id"])
        membership = target.membership
        issued = checked(api.post(agents, json={
            "display_name": "Skills agent", "memberships": [membership], "expires_at": None,
        }), 201)
        agent_id = issued["metadata"]["agent_id"]
        cleanup.callback(_remove_agent, api, f"{agents}/{agent_id}", issued["metadata"]["credential_id"])
        path = f"/api/admin/permissions/targets/agent/{agent_id}/skill-grants"
        initial = checked(api.get(path))
        assert initial["target"] == {"kind": "agent", "target_id": agent_id}
        assert initial["requires_opt_in"] is True and initial["enabled"] is False
        staged = checked(api.put(path, json={
            "expected_etag": initial["etag"], "enabled": False, "direct": [ref],
        }))
        assert staged["direct"] == [ref] and staged["effective"] == []

        transport = StreamableHttpTransport(
            os.environ["UMBOD_TEST_MCP_B_URL"], headers={"Authorization": f"Bearer {issued['token']}"},
        )
        async with Client(transport, extensions=[SkillsClientExtension()]) as client:
            assert await client.list_skills() == []
            enabled = checked(api.put(path, json={
                "expected_etag": staged["etag"], "enabled": True, "direct": [ref],
            }))
            assert enabled["effective"] == [ref]
            assert [item.uri for item in await client.list_skills(cache_mode="refresh")] == [uri]
            manifest = await client.get_skill(uri, cache_mode="refresh")
            assert isinstance(manifest.resources, list)
            assert {item.uri for item in manifest.resources} == {uri, asset}
            [instructions] = await client.read_resource(uri)
            assert isinstance(instructions, TextResourceContents) and "Read the labels." in instructions.text

            def group_assignment(operation: str) -> None:
                checked(api.patch(
                    target.path("skill-grants"),
                    json={"operation": operation, "resource": {"kind": "skill", **ref}, "action": "use"},
                ), 204)

            group_assignment("grant")
            cleanup.callback(group_assignment, "revoke")
            overlap = checked(api.get(path))
            assert overlap["inherited"] == [{**membership, "skills": [ref]}]
            inherited = checked(api.put(path, json={
                "expected_etag": overlap["etag"], "enabled": True, "direct": [],
            }))
            assert inherited["direct"] == [] and inherited["effective"] == [ref]
            assert (await client.read_skill(uri, cache_mode="refresh")).name == "triage"
            [labels] = await client.read_resource(asset)
            assert isinstance(labels, BlobResourceContents) and b64decode(labels.blob) == b"\x00\xff"
            group_assignment("revoke")
            assert await client.list_skills(cache_mode="refresh") == []
            with pytest.raises(MCPError, match="Unknown skill URI"):
                await client.get_skill(uri, cache_mode="refresh")
            with pytest.raises(MCPError):
                await client.read_resource(asset)


@pytest.mark.asyncio
async def test_skill_source_deletion_receipt_crosses_signed_mcp_and_browser_workers(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str, skill_source: SourcePosition,
) -> None:
    source, _, _ = skill_source
    identity = {"source_id": source["id"]}
    version = source["configuration_version"]
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        await assert_action_receipt(admin, {
            "operation": "delete_skill_source", **identity, "expected_configuration_version": version,
        }, {
            **identity, "name": source["name"], "configuration_version": version,
            "publication_version": 0, "pending": "none", "grant_count": 0,
        }, identity)
    with workspace_client(runtime_endpoints) as rest:
        sources = rest.get(_SOURCES).raise_for_status().json()["items"]
        assert source["id"] not in {item["id"] for item in sources}


@pytest.mark.asyncio
async def test_administrator_discovers_same_skill_source_types_as_rest(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str,
) -> None:
    async with httpx2.AsyncClient(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"],
        headers={"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}, timeout=30,
    ) as rest:
        expected = (await rest.get("/api/admin/skill-source-types")).raise_for_status().json()
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        types = await admin.call_tool(
            "admin_discover", {"request": {"operation": "list_skill_source_types"}}
        )
        assert types.structured_content is not None
        assert types.structured_content["result"]["result"] == expected
        items = expected["items"]
        assert "github" in [item["type"] for item in items]


@pytest.mark.asyncio
async def test_skill_setup_is_private_and_browser_cancellation_reaches_mcp(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str,
) -> None:
    key = str(uuid4())
    proposal = {"action": "create", "source": {
        "type": "github", "name": "Private review",
        "config": {
            "repository_url": "https://github.com/example/skills", "ref": "main",
            "directory": ".", "access": {"type": "public"},
        },
    }}
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        prepared = await admin.call_tool("admin_apply", {"request": {
            "operation": "prepare_skill_source_setup", "idempotency_key": key, "proposal": proposal,
        }})
        assert prepared.structured_content is not None
        pending = prepared.structured_content["result"]["result"]
        assert pending["status"] == "waiting_for_user"
        assert "proposal" not in pending
        setup_id = pending["setup_id"]
        suffix = f"/setup/skills/{setup_id}"
        assert pending["review_url"].endswith(suffix)
        origin = pending["review_url"].removesuffix(suffix)
        path = f"/api/admin/skill-source-setups/{setup_id}"
        headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin", "X-Umbod-Web-Request": "1"}
        async with httpx2.AsyncClient(
            base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30,
        ) as browser:
            browser.headers["Authorization"] = f'Bearer {os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]}'
            assert (await browser.get(path)).status_code == 404
            browser.headers["Authorization"] = f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'
            review = await browser.get(path)
            assert review.raise_for_status().json()["proposal"] == proposal
            assert review.headers["cache-control"] == "no-store"
            assert review.headers["referrer-policy"] == "no-referrer"
            cancelled = await browser.post(f"{path}/cancel", json={})
            assert cancelled.raise_for_status().json()["status"] == "cancelled"
        recovered = await admin.call_tool("admin_inspect", {"request": {
            "operation": "read_skill_source_setup", "idempotency_key": key,
        }})
        assert recovered.structured_content is not None
        assert recovered.structured_content["result"]["result"] == cancelled.json()


@pytest.mark.asyncio
async def test_administrator_lists_and_inspects_the_rest_skill_source(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str, skill_source: SourcePosition,
) -> None:
    source, position, total = skill_source
    source_id = str(UUID(source["id"]))
    summary = {key: source[key] for key in ("id", "name", "type", "configuration_version")}
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        for offset, expected in ((position, [summary]), (total, [])):
            page = await admin.call_tool("admin_discover", {"request": {
                "operation": "list_skill_sources", "offset": offset, "limit": 1,
            }})
            assert page.structured_content is not None
            assert page.structured_content["result"]["result"]["items"] == expected

        inspected = await admin.call_tool("admin_inspect", {"request": {
            "operation": "read_skill_source", "source_id": source_id,
        }})
        assert inspected.structured_content is not None
        result = inspected.structured_content["result"]["result"]
        assert result["source"] == source
        assert result["sync"]["configuration_version"] == source["configuration_version"]
        assert result["sync"]["published"]["kind"] == "unpublished"


@pytest.mark.asyncio
async def test_administrator_rejects_stale_preview_before_resolving_github_access(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str, skill_source: SourcePosition,
) -> None:
    source, _, _ = skill_source
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        preview = await admin.call_tool("admin_apply", {"request": {
            "operation": "preview_skill_source",
            "source_id": source["id"],
            "expected_configuration_version": source["configuration_version"] + 1,
        }}, raise_on_error=False)
        assert preview.is_error
        assert preview.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "stale_preview"


@pytest.mark.asyncio
async def test_skill_lifecycle_rejects_unknown_candidates_and_secret_fields(
    runtime_endpoints: RuntimeEndpoints, administrator_token: str, skill_source: SourcePosition,
) -> None:
    source, _, _ = skill_source
    config = source["config"]
    definition = {
        "type": source["type"], "name": source["name"],
        "config": {**config, "access": {**config["access"], "private_key": "invalid-probe"}},
    }
    async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as admin:
        connections = await admin.call_tool("admin_discover", {"request": {"operation": "list_github_app_connections"}})
        assert connections.structured_content is not None
        invalid = await admin.call_tool("admin_inspect", {"request": {
            "operation": "validate_skill_source", "source": definition,
        }}, raise_on_error=False)
        assert invalid.is_error and "invalid-probe" not in repr(invalid)
        for request in (
            {"operation": "publish_skill_source", "source_id": source["id"], "candidate_id": str(uuid4())},
            {"operation": "delete_skill_source", "source_id": source["id"], "expected_configuration_version": source["configuration_version"] + 1},
        ):
            failed = await admin.call_tool("admin_apply", {"request": request}, raise_on_error=False)
            assert failed.is_error
        state = await admin.call_tool("admin_inspect", {"request": {"operation": "read_skill_source", "source_id": source["id"]}})
        assert state.structured_content is not None
        assert state.structured_content["result"]["result"]["sync"]["published"]["kind"] == "unpublished"
