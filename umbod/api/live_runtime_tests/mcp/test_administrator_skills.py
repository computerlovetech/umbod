import json
import os
import ssl
import subprocess
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest

from live_runtime_tests.support.deletion import assert_action_receipt, delete_skill_source, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import mcp_client, proxy_token

pytestmark = pytest.mark.live_signed_identity

_SOURCES = "/api/admin/skill-sources"
_CREATE_OFFLINE_SOURCE = """
import asyncio
import sys

from umbod.config import load_server_app_config
from umbod.core.skills.configuration import ConfiguredSkillSource, GitHubSourceDefinition
from umbod.core.skills.store import DatabaseSkillSourceConfigurationStore
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider


async def create_source() -> None:
    source = GitHubSourceDefinition.model_validate_json(sys.stdin.read())
    config = load_server_app_config(".env")
    runtime = ConfiguredPersistenceRuntimeProvider(config.connector_store).create()
    try:
        await runtime.readiness.ensure_ready()
        store = DatabaseSkillSourceConfigurationStore(runtime.database)
        created = await store.create(source)
        if not isinstance(created, ConfiguredSkillSource):
            raise RuntimeError(created.value)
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
                    "--", "python", "-c", _CREATE_OFFLINE_SOURCE,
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
