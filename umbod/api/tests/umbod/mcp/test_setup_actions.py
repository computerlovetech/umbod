from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastmcp import Client, Context
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from mcp.client.extension import advertise

from umbod.mcp.administrator import setup_app
from tests.umbod.mcp.portable_draft_support import (
    APPLY,
    CREATE,
    ISSUE_TRACKER_FIXTURE,
    SUBMISSION_FIXTURE,
    SUBMIT,
    draft_harness,
    packaged_setup_harness,
    tool_payload,
    prepare_arguments,
    setup_request,
)


pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("setup_bundle")]
_ACTION = "connector_setup_action"
_SETTINGS = {"workspace": "private-review-workspace", "mode": "preview"}


@pytest.fixture
def setup_bundle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asset = tmp_path / "index.html"
    asset.write_text('<main data-origin="__UMBOD_ADMIN_REVIEW_ORIGIN__">Review</main>', encoding="utf-8")
    monkeypatch.setattr(setup_app, "SETUP_APP_BUNDLE", asset)


@pytest.fixture
def app_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def supports_ui(self: Context, extension_id: str) -> bool:
        return extension_id == UI_EXTENSION_ID

    monkeypatch.setattr(Context, "client_supports_extension", supports_ui)


async def _prepare(client: Client, *, http: bool = False) -> dict[str, Any]:
    source = ISSUE_TRACKER_FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",', 'configuration={"type": "object", "additionalProperties": False,',
    ) if http else SUBMISSION_FIXTURE.read_text(encoding="utf-8").replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        'return ConfigurationCheckResult.valid() if configuration["mode"] == "preview" else ConfigurationCheckResult.invalid(message="Invalid mode")',
    )
    draft = tool_payload(await client.call_tool(CREATE, {"source": source}))
    submitted = tool_payload(await client.call_tool(SUBMIT, {key: draft[key] for key in ("draft_id", "revision_id")}))
    arguments = prepare_arguments(submitted["connector_id"], submitted["revision_id"])
    if not http:
        arguments["configuration"] = {"settings": _SETTINGS}
    pending = tool_payload(await client.call_tool(APPLY, setup_request(arguments)))["result"]["result"]
    return {
        "setup_id": pending["setup_id"], "connector_id": submitted["connector_id"].removeprefix("portable:"),
        "active_revision_id": submitted["revision_id"],
    }


async def test_app_client_discovers_and_reads_the_bundled_review(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness:
        await harness.set_enabled(True)
        async with Client(
            harness.connect("admin").transport, mode="legacy",
            extensions=[advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})],
        ) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert tools[APPLY].meta["ui"]["resourceUri"] == setup_app.SETUP_APP_URI
            assert tools[_ACTION].meta["ui"]["visibility"] == ["app"]
            resource, = await client.read_resource(setup_app.SETUP_APP_URI)
            assert resource.mime_type == UI_MIME_TYPE
            assert resource.text == '<main data-origin="">Review</main>'


async def test_setup_action_hidden_without_app_client(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect("admin") as client:
        await harness.set_enabled(True)
        assert _ACTION not in {tool.name for tool in await client.list_tools()}
        result = await client.call_tool(_ACTION, {"action": "review", "setup_id": str(uuid4())}, raise_on_error=False)
        assert result.is_error and result.structured_content is None


@pytest.mark.parametrize(("token", "enabled"), [("admin", False), ("member", True), ("scoped_admin", True), ("missing_issuer", True)])
@pytest.mark.usefixtures("app_client")
async def test_setup_app_requires_portable_author_access(
    monkeypatch: pytest.MonkeyPatch, token: str, enabled: bool,
) -> None:
    async with draft_harness(monkeypatch) as harness, harness.connect(token) as client:
        await harness.set_enabled(enabled)
        assert _ACTION not in {tool.name for tool in await client.list_tools()}
        result = await client.call_tool(_ACTION, {"action": "review", "setup_id": str(uuid4())}, raise_on_error=False)
        assert result.is_error and result.structured_content is None


@pytest.mark.usefixtures("app_client")
async def test_app_only_settings_review_save_and_publish(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (harness, client, _):
        tool = next(tool for tool in await client.list_tools() if tool.name == _ACTION)
        assert tool.meta and tool.meta["ui"]["visibility"] == ["app"]
        assert set(tool.input_schema["properties"]) == {"action", "setup_id", "connector_id", "active_revision_id", "configuration"}
        ids = await _prepare(client)
        review = {"action": "review", "setup_id": ids["setup_id"]}
        pending = await client.call_tool(_ACTION, review)
        assert _SETTINGS["workspace"] not in repr(pending.content)
        data = tool_payload(pending)
        assert data["status"] == "waiting_for_user"
        assert pending.meta["umbod/configuration"] == _SETTINGS
        assert _SETTINGS["workspace"] not in repr(data)
        assert data["http_targets"] == []
        assert {field["name"] for field in data["configuration_fields"]} == set(_SETTINGS)
        assert set(data) == {
            "status", "connector_id", "active_revision_id", "connector_name", "expires_at",
            "configuration_fields", "http_targets",
        }
        competing = prepare_arguments(f"portable:{ids['connector_id']}", ids["active_revision_id"])
        competing["configuration"] = {"settings": {"workspace": "other"}}
        second = tool_payload(await client.call_tool(APPLY, setup_request(competing)))["result"]["result"]
        publish = {"action": "publish", **ids}
        save = {"action": "save", **ids, "configuration": _SETTINGS}
        for invalid in (
            publish, {**save, "connector_id": str(uuid4())}, {**save, "active_revision_id": str(uuid4())},
            {**save, "configuration": {**_SETTINGS, "mode": "review"}},
            {**save, "configuration": {**_SETTINGS, "token": "private-credential"}},
            {**save, "configuration": {"workspace": ["private-credential"]}},
        ):
            rejected = await client.call_tool(_ACTION, invalid, raise_on_error=False)
            assert rejected.is_error and "private-credential" not in repr(rejected)
        expected = {"connector_id": ids["connector_id"], "active_revision_id": ids["active_revision_id"]}
        assert tool_payload(await client.call_tool(_ACTION, save)) == {"status": "ready", **expected}
        assert tool_payload(await client.call_tool(_ACTION, review)) == {"status": "ready", **expected}
        assert tool_payload(await client.call_tool(_ACTION, {**review, "setup_id": second["setup_id"]})) == {
            "status": "needs_attention", "reason": "configuration_changed",
        }
        for key in expected:
            assert (await client.call_tool(_ACTION, {**publish, key: str(uuid4())}, raise_on_error=False)).is_error
        assert tool_payload(await client.call_tool(_ACTION, publish)) == {"status": "published", **expected}
        logs = repr(harness.logs.invocation_records())
        assert _SETTINGS["workspace"] not in logs and "private-credential" not in logs


@pytest.mark.usefixtures("app_client")
async def test_app_reviews_target_requirements_but_requires_browser_for_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    async with packaged_setup_harness(monkeypatch, tmp_path) as (_, client, _):
        ids = await _prepare(client, http=True)
        review = {"action": "review", "setup_id": ids["setup_id"]}
        data = tool_payload(await client.call_tool(_ACTION, review))
        target, = data["http_targets"]
        assert target["target_id"] == "tracker" and target["authentication_type"] == "bearer"
        assert "bearer_token" not in target
        result = await client.call_tool(_ACTION, {"action": "save", **ids, "configuration": {"project": "test"}}, raise_on_error=False)
        assert result.is_error and "browser" in repr(result.content)
        assert tool_payload(await client.call_tool(_ACTION, review)) == data
