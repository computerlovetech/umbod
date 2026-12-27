from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from jsonschema import Draft202012Validator
from mcp.client.extension import advertise

from tests.umbod.mcp.sdk_draft_support import (
    APPLY, CREATE, SUBMISSION_FIXTURE, draft_harness, prepare_arguments, setup_request, tool_payload,
)
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import open_sdk_draft_validator
from umbod.mcp.administrator import setup_app
from umbod.mcp.sdk_draft_names import SDK_DRAFT_TOOL_NAMES


pytestmark = pytest.mark.asyncio


class _ProbePackage:
    def __init__(self, source: str) -> None:
        self.source = source

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: self.source}


@pytest_asyncio.fixture
async def installed(monkeypatch: pytest.MonkeyPatch, shared_persistence: PersistenceRuntime) -> None:
    source = SUBMISSION_FIXTURE.read_text(encoding="utf-8").replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        "return ConfigurationCheckResult(valid=True)",
    )
    candidate = source.replace("Detect accidental execution", "Detect unintended execution") + '''

@connector.prompt(name="probe", description="Read the probe.", input_schema={
    "type": "object", "properties": {}, "additionalProperties": False,
})
async def describe_probe(*, configuration: dict[str, str], context: HttpContext) -> str:
    return "Probe"
'''
    package = InstalledPackage("example-tools", "/private/package.dist-info", ("probe",))
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0) as validator:
        for generation, entry in enumerate((source, candidate), start=1):
            result = await reconcile_installed(
                shared_persistence.database, InstalledSelection(generation, (package,)), validator, _ProbePackage(entry),
            )
            assert result is ReconcileResult.APPLIED
    monkeypatch.setattr("tests.umbod.mcp.sdk_draft_support.prepared_inmemory_runtime", AsyncMock(return_value=shared_persistence))


async def _inspect(client: Client, operation: str, connector: dict[str, str]) -> dict[str, Any]:
    result = await client.call_tool("admin_inspect", {"request": {"operation": operation, "connector": connector}})
    return tool_payload(result)["result"]["result"]


@pytest.mark.usefixtures("installed")
async def test_installed_setup_and_revision_switch_without_draft_access(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asset = tmp_path / "index.html"
    asset.write_text("<main>Review</main>", encoding="utf-8")
    monkeypatch.setattr(setup_app, "SETUP_APP_BUNDLE", asset)
    async with draft_harness(monkeypatch) as harness, Client(
        harness.connect("admin").transport, mode="legacy",
        extensions=[advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})],
    ) as client:
        await harness.set_enabled(False)
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert SDK_DRAFT_TOOL_NAMES.isdisjoint(tools)
        assert "apply_sdk_revision" in repr(tools[APPLY].input_schema)
        assert "inspect_sdk_revision" in repr(tools["admin_inspect"].input_schema)
        rejected = await client.call_tool(CREATE, {"source": "not allowed"}, raise_on_error=False)
        assert rejected.is_error
        inventory = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
        entry, = tool_payload(inventory)["result"]["result"]
        assert entry["status"] == "unconfigured" and not entry["configured"] and not entry["ready"]
        assert entry["available_actions"] == ["configure"]
        assert "icon_data_url" not in entry
        connector = entry["connector"]
        status = await _inspect(client, "read_sdk_revision_status", connector)
        assert status["installation"] == entry["installation"] == {
            "distribution": "example-tools", "directory": "probe", "delivery_generation": 2,
            "delivery_status": "pending", "revision_enabled": True,
        }
        assert not status["authoring_enabled"] and not status["published"]
        assert "/private/" not in repr((entry, status)) and "draft_id" not in repr((entry, status))
        configuration = await _inspect(client, "read_connector_configuration", connector)
        assert configuration["setup"] != "not_available"
        proposal = prepare_arguments(connector["connector_id"], status["active_revision_id"])
        proposal["configuration"] = {"settings": {"workspace": "unconfirmed"}}
        schema = Draft202012Validator(tools[APPLY].input_schema)
        schema.validate(setup_request(proposal))
        for kind in ("SDK", "downstream_mcp"):
            rejected = setup_request({**proposal, "connector": {**connector, "connector_kind": kind}})
            assert not schema.is_valid(rejected)
            assert (await client.call_tool(APPLY, rejected, raise_on_error=False)).is_error
        prepared = await client.call_tool(APPLY, setup_request(proposal))
        pending = tool_payload(prepared)["result"]["result"]
        assert pending["status"] == "waiting_for_user"
        assert pending["review_url"].endswith(f"/setup/{pending['setup_id']}")
        assert "unconfirmed" not in repr(prepared)
        request = {"operation": "read_setup", "setup_id": pending["setup_id"]}
        recovered = await client.call_tool("admin_inspect", {"request": request})
        assert tool_payload(recovered)["result"]["result"] == pending
        pair = {
            "connector": connector, "expected_active_revision_id": status["active_revision_id"],
            "candidate_revision_id": status["candidate_revision_id"],
        }
        command = {"request": {"operation": "apply_sdk_revision", **pair}}
        assert (await client.call_tool(APPLY, command, raise_on_error=False)).is_error
        async with harness.connect("member") as member:
            assert (await member.call_tool(APPLY, command, raise_on_error=False)).is_error
            assert (await member.call_tool("admin_inspect", {"request": request}, raise_on_error=False)).is_error
        action = "connector_setup_action"
        pending_review = tool_payload(await client.call_tool(action, {"action": "review", "setup_id": pending["setup_id"]}))
        receipt = {
            "setup_id": pending["setup_id"], "connector_id": pending_review["connector_id"],
            "active_revision_id": status["active_revision_id"],
        }
        saved = await client.call_tool(action, {
            "action": "save", **receipt, "configuration": {"workspace": "private-value", "mode": "preview"},
        })
        assert tool_payload(saved)["status"] == "ready"
        published = await client.call_tool(action, {"action": "publish", **receipt})
        assert tool_payload(published)["status"] == "published"
        inventory = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
        current, = tool_payload(inventory)["result"]["result"]
        assert current["status"] == "published" and current["configured"] and current["ready"]
        assert current["available_actions"] == ["configure", "unpublish"]
        review = await client.call_tool("admin_inspect", {"request": {"operation": "inspect_sdk_revision", **pair}})
        comparison = tool_payload(review)["result"]["result"]
        assert comparison["disposition"] == "direct"
        assert comparison["prompts"] == {"added": [{
            "name": "probe", "description": "Read the probe.", "handler_id": "prompt:probe",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        }], "removed": [], "changed": []}
        assert comparison["resources"] == {"added": [], "removed": [], "changed": []}
        assert comparison["connection_test"] == {"before": "", "after": ""}
        applied = await client.call_tool(APPLY, command)
        assert tool_payload(applied)["result"]["result"]["active_revision_id"] == pair["candidate_revision_id"]
        assert "private-value" not in repr((review, applied))


@pytest.mark.usefixtures("installed")
async def test_gateway_exposes_installed_operations_without_editor(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch, mode="deferred") as harness, harness.connect("admin") as client:
        await harness.set_enabled(False)
        results = tool_payload(await client.call_tool("search_tools", {"query": "admin", "limit": 50}))
        matches = {item["tool_name"]: item["input_schema"] for item in results["matches"]}
        assert "apply_sdk_revision" in repr(matches[APPLY])
        assert "inspect_sdk_revision" in repr(matches["admin_inspect"])
        assert SDK_DRAFT_TOOL_NAMES.isdisjoint(matches)
