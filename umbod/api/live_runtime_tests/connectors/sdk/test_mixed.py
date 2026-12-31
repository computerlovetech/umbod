import asyncio
import base64
import json
import os
import ssl
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.client.transports import StreamableHttpTransport
from mcp.client.extension import advertise

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.mixed import ListChanges, MixedAccess, Picker
from live_runtime_tests.support.sdk import (
    CATALOG, CREATE, INVENTORY, LIST, SAVE, SUBMIT, VALIDATE, configuration_changes,
    authoring, prepare_configuration,
)
from live_runtime_tests.support.group_target import GroupTarget, group_target
from umbod.core.identity.sdk import managed_id_from_permission_id


pytestmark = pytest.mark.live_installed

_KEYS = (
    ("tool", "greet"), ("prompt", "greet"), ("resource", "welcome://local"),
    ("resource_template", "welcome://local/{visitor}"), ("tool", "inspect"),
)
_SECTIONS = "include=tools&include=prompts&include=resources"


def _prior_drafts() -> list[str]:
    path = Path(os.environ["UMBOD_TEST_INSTALLED_RECEIPT"])
    return [json.loads(path.read_text(encoding="utf-8"))["draft_id"]] if path.exists() else []


def _icon(api: httpx2.Client, identifier: str) -> str:
    row, = [
        entry for group in checked(api.get(INVENTORY))["items"] for entry in group["connectors"]
        if entry["id"] == identifier
    ]
    assert row["status"] == "published" and row["ready"]
    assert "unpublish" in row["available_actions"] and "publish" not in row["available_actions"]
    return row["icon_data_url"]


def _values(workspace: str) -> dict[str, object]:
    return {"workspace": workspace, "suffix": "", "enabled": False, "copies": 0, "scale": 0.5}


def _save(api: httpx2.Client, identifier: str, values: dict[str, object]) -> None:
    url = f"{CATALOG}/{identifier}/configuration"
    form = checked(api.get(url))
    assert checked(api.post(f"{url}/validations", json={"configuration": values}))["valid"] is True
    changes = {**configuration_changes(form), "configuration": values}
    saved = prepare_configuration(api, form, changes).save(api)
    assert saved["values"] == values and saved["configured"]
    assert saved["values"]["enabled"] is False and type(saved["values"]["copies"]) is int
    assert saved["revision"] != form["revision"]


def _grant(api: httpx2.Client, target: GroupTarget, identifier: str, keys: tuple[tuple[str, str], ...], status: str) -> None:
    target.patch_connectors(api, {"capabilities": [
        {"connector_id": f"sdk:{identifier}", "capability_kind": kind,
         "capability_key": key, "permission_status": status}
        for kind, key in keys
    ]})


def _inactive_catalog(api: httpx2.Client, target: GroupTarget, identifier: str) -> dict[str, Any]:
    url = f"{CATALOG}/{identifier}/capabilities"
    catalog = checked(api.get(f"{url}?{_SECTIONS}"))
    states = {
        **{("tool", row["name"]): row["activation_status"] for row in catalog["tools"]},
        **{("prompt", row["name"]): row["activation_status"] for row in catalog["prompts"]},
        **{(row["kind"], row["uri"]): row["activation_status"] for row in catalog["resources"]},
    }
    assert states == dict.fromkeys(_KEYS, "disabled")
    exposure = f"{url}?include=exposure"
    before = checked(api.get(exposure))
    rejected = target.request_connectors(api, {"exposures": [{
        "connector_id": f"sdk:{identifier}", "expected_revision": before["exposure"]["revision"],
        "mode": "deferred",
    }]})
    assert checked(rejected, 422)["detail"]["code"] == "direct_tools_required"
    assert checked(api.get(exposure)) == before
    return {section: catalog[section] for section in ("tools", "prompts", "resources")}


async def _publish(api: httpx2.Client, target: GroupTarget, access: MixedAccess, events: ListChanges, workspace: str) -> None:
    endpoint = f"{CATALOG}/{access.identifier}"
    _save(api, access.identifier, _values(workspace))
    assert checked(api.post(f"{endpoint}/publish"))["publication_status"] == "published"
    assert not any(await access.listing())
    checked(api.patch(f"{endpoint}/capabilities?{_SECTIONS}", json={"operations": [
        {"operation": "set_capability_activation", "capability_kind": kind,
         "capability_key": key, "activation_status": "enabled"}
        for kind, key in _KEYS
    ]}))
    _grant(api, target, access.identifier, _KEYS[:1], "enabled")
    async with asyncio.timeout(15):
        while not (await access.listing())[0]:
            await asyncio.sleep(0.25)
    assert await access.listing() == (True, False, False, False, False)
    await access.assert_tool("Hello A " + workspace)
    await access.assert_reads_denied()
    events.clear()
    _grant(api, target, access.identifier, _KEYS[1:], "enabled")
    await events.wait()
    picker = await access.exercise("A", _values(workspace))
    events.clear()
    _save(api, access.identifier, _values(workspace + "-updated"))
    await picker.assert_stale(access.client)
    await events.wait()
    picker = await access.exercise("A", _values(workspace + "-updated"))
    events.clear()
    _grant(api, target, access.identifier, _KEYS[1:], "disabled")
    await picker.assert_stale(access.client)
    await access.assert_reads_denied()
    await events.wait()
    assert await access.listing() == (True, False, False, False, False)
    await access.assert_tool("Hello A " + workspace + "-updated")
    _grant(api, target, access.identifier, _KEYS[1:], "enabled")
    await access.wait_for_all()
    await picker.assert_stale(access.client)


async def _create_pair(
    api: httpx2.Client, author: Client[Any], consumer: Client[Any], events: ListChanges,
    installed: dict[str, Any], bundle: dict[str, Any],
) -> dict[str, str]:
    assert installed["status"] == "unconfigured"
    with authoring(api):
        existing = (await author.call_tool(LIST, {"limit": 2})).structured_content
        expected = await asyncio.to_thread(_prior_drafts)
        assert existing is not None and [draft["draft_id"] for draft in existing["drafts"]] == expected
        created = (await author.call_tool(CREATE, bundle)).structured_content
        assert created is not None
        revision = {key: created[key] for key in ("draft_id", "revision_id")}
        submitted = (await author.call_tool(SUBMIT, revision)).structured_content
        assert submitted is not None and submitted["status"] == "inactive"
    authored_id = str(managed_id_from_permission_id(submitted["connector_id"]))
    assert authored_id != installed["id"]
    target = group_target(api, "admin")
    assert _inactive_catalog(api, target, installed["id"]) == _inactive_catalog(api, target, authored_id)
    package = MixedAccess(consumer, installed["id"])
    authored = MixedAccess(consumer, authored_id)
    await _publish(api, target, package, events, "installed")
    await _publish(api, target, authored, events, "authored")
    first = await package.open_picker()
    second = await authored.open_picker()
    assert first.uri != second.uri and first.submit != second.submit
    await Picker(second.submit, first.ticket, second.uri).assert_stale(consumer)
    await first.assert_accepted(consumer, "Hello A installed-updated")
    icon = "data:image/svg+xml;base64," + base64.b64encode(bundle["files"]["icon.svg"].encode()).decode()
    assert _icon(api, installed["id"]) == _icon(api, authored_id) == icon
    return {"installed": installed["id"], "authored": authored_id, "icon": icon, **revision}


async def _review_uploads(api: httpx2.Client, client: Client[Any], receipt: dict[str, str]) -> None:
    for workspace in ("installed", "authored"):
        access = MixedAccess(client, receipt[workspace])
        await access.wait_for_all()
        picker = await access.open_picker()
        url = f"{CATALOG}/{access.identifier}/capabilities?include=tools"
        for revision, mode in enumerate(("ask", "direct")):
            checked(api.patch(url, json={"operations": [{
                "operation": "set_capability_invocation_policy", "capability_kind": "tool",
                "capability_key": "inspect", "mode": mode, "expected_revision": revision,
            }]}))
            await picker.assert_stale(client)
            picker = await access.open_picker()
            if mode == "ask":
                await picker.approve(client, f"Hello A {workspace}-updated")


async def _switch(
    api: httpx2.Client, access: MixedAccess, events: ListChanges, workspace: str,
) -> Picker:
    endpoint = f"{CATALOG}/{access.identifier}"
    values = _values(workspace + "-updated")
    assert checked(api.get(f"{endpoint}/configuration"))["values"] == values
    status = checked(api.get(f"{endpoint}/revision/status"))
    assert status["published"] and status["candidate_revision_id"]
    pair = {
        "candidate_revision_id": status["candidate_revision_id"],
        "expected_active_revision_id": status["active_revision_id"],
    }
    review = checked(api.post(f"{endpoint}/revision/inspect", json=pair))
    assert review["blockers"] == []
    for section in ("tools", "prompts", "resources"):
        assert review[section] == {"added": [], "removed": [], "changed": []}
    picker = await access.exercise("A", values)
    events.clear()
    switched = checked(api.post(f"{endpoint}/revision/apply", json=pair))
    assert switched["active_revision_id"] == pair["candidate_revision_id"]
    await picker.assert_stale(access.client)
    await events.wait()
    return await access.exercise("B", values)


async def _replace_pair(
    api: httpx2.Client, author: Client[Any], consumer: Client[Any], events: ListChanges,
    receipt: dict[str, str], bundle: dict[str, Any],
) -> None:
    icon = "data:image/svg+xml;base64," + base64.b64encode(bundle["files"]["icon.svg"].encode()).decode()
    assert icon != receipt["icon"] == _icon(api, receipt["installed"])
    installed = await _switch(api, MixedAccess(consumer, receipt["installed"]), events, "installed")
    assert _icon(api, receipt["installed"]) == icon
    receipt.update(submit=installed.submit, uri=installed.uri)
    with authoring(api):
        saved = (await author.call_tool(SAVE, {
            "draft_id": receipt["draft_id"], "expected_revision_id": receipt["revision_id"], **bundle,
        })).structured_content
        assert saved is not None
        report = (await author.call_tool(VALIDATE, {
            "draft_id": receipt["draft_id"], "revision_id": saved["revision_id"],
        })).structured_content
        assert report is not None and report["status"] == "valid"
        assert _icon(api, receipt["authored"]) == receipt["icon"]
        await _switch(api, MixedAccess(consumer, receipt["authored"]), events, "authored")
        assert _icon(api, receipt["authored"]) == icon
        receipt["icon"] = icon


@pytest.mark.asyncio
async def test_same_mixed_bundle_serves_independent_routes_across_rollouts(runtime_endpoints: RuntimeEndpoints) -> None:
    generation = int(os.environ["UMBOD_TEST_INSTALLED_GENERATION"])
    path = Path(os.environ["UMBOD_TEST_INSTALLED_RECEIPT"]).with_name("mixed-receipt.json")
    bundle = json.loads(path.with_name("mixed-bundle.json").read_text(encoding="utf-8"))
    bearer = runtime_endpoints.bearer_token
    url = os.environ["UMBOD_TEST_MCP_B_URL"]
    admin_url = runtime_endpoints.admin_mcp_url
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url, headers={"Authorization": f"Bearer {bearer}"}, timeout=30) as api,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        rows = [
            entry for group in checked(api.get(INVENTORY))["items"] for entry in group["connectors"]
            if entry.get("installation") and entry["installation"]["directory"] == "mixed"
        ]
        events = ListChanges()
        transport = StreamableHttpTransport(url, headers={"Authorization": f"Bearer {proxy_token(url, bearer, identity)}"})
        extensions = [advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]})]
        async with (
            mcp_client(admin_url, proxy_token(admin_url, bearer, identity)) as author,
            Client(transport, extensions=extensions, message_handler=events, mode="legacy", timeout=30, cache=False) as consumer,
        ):
            assert transport.get_session_id()
            if generation == 1:
                installed, = rows
                receipt = await _create_pair(api, author, consumer, events, installed, bundle)
                primary_url = runtime_endpoints.mcp_url
                headers = {"Authorization": f"Bearer {proxy_token(primary_url, bearer, identity)}"}
                primary = StreamableHttpTransport(primary_url, headers=headers)
                async with Client(primary, extensions=extensions, timeout=30, cache=False) as approver:
                    await _review_uploads(api, approver, receipt)
            else:
                receipt = json.loads(path.read_text(encoding="utf-8"))
                if generation == 3:
                    assert not rows
                    assert _icon(api, receipt["authored"]) == receipt["icon"]
                    withdrawn = MixedAccess(consumer, receipt["installed"])
                    await withdrawn.assert_withdrawn(receipt["submit"], receipt["uri"])
                    await MixedAccess(consumer, receipt["authored"]).exercise("B", _values("authored-updated"))
                    return
                installed, = rows
                assert installed["id"] == receipt["installed"]
                assert installed["installation"]["delivery_status"] == "pending"
                await _replace_pair(api, author, consumer, events, receipt, bundle)
            path.write_text(json.dumps(receipt), encoding="utf-8")
