import asyncio
import json
import os
import ssl
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastmcp import Client

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.greeter import Greeter
from live_runtime_tests.support.group_target import GroupTarget
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.sdk import (
    CATALOG, CREATE, INVENTORY, SAVE, SUBMIT, VALIDATE, authoring, configuration_changes,
    sdk_authoring_enabled, prepare_configuration,
)
from umbod.core.identity.sdk import managed_id_from_permission_id


pytestmark = pytest.mark.live_installed


def _inventory(api: httpx2.Client) -> list[dict[str, Any]]:
    return [item for group in checked(api.get(INVENTORY))["items"] for item in group["connectors"]]


def _assert_status(api: httpx2.Client, identifier: str, expected: str) -> None:
    row, = [item for item in _inventory(api) if item["id"] == identifier]
    assert row["status"] == expected
    assert row["configured"] is (expected != "unconfigured")
    assert "configure" in row["available_actions"]
    assert "icon_data_url" not in row


def _publish(api: httpx2.Client, connector_id: str) -> None:
    endpoint = f"{CATALOG}/{connector_id}"
    configuration_url = f"{endpoint}/configuration"
    _assert_status(api, connector_id, "unconfigured")
    form = checked(api.get(configuration_url))
    assert not form["configured"]
    configuration = {"mode": "ready"}
    validation = checked(api.post(f"{configuration_url}/validations", json={"configuration": configuration}))
    assert validation["valid"] is True
    directory = {
        "origin": "https://directory.example", "authentication_type": "bearer",
        "bearer_token": "kind-sdk-bearer-not-for-egress",
    }
    changes = {**configuration_changes(form, directory=directory), "configuration": configuration}
    saved = prepare_configuration(api, form, changes).save(api)
    assert directory["bearer_token"] not in str(saved)
    _assert_status(api, connector_id, "draft")
    checked(api.post(f"{endpoint}/publish"))
    _assert_status(api, connector_id, "published")


async def _submit(author: Client[Any], bundle: dict[str, Any]) -> dict[str, str]:
    created = (await author.call_tool(CREATE, bundle)).structured_content
    assert created is not None
    revision = {key: created[key] for key in ("draft_id", "revision_id")}
    receipt = (await author.call_tool(SUBMIT, revision)).structured_content
    assert receipt is not None and receipt["revision_id"] == revision["revision_id"]
    return {**revision, "authored": str(managed_id_from_permission_id(receipt["connector_id"]))}


async def _review_live_settings(
    api: httpx2.Client, consumer: Client[Any], tool: str, endpoint: str,
) -> None:
    url = f"{endpoint}/configuration"
    before = checked(api.get(url))
    assert before["published"] and before["values"] == {"mode": "ready"}
    changes = configuration_changes(before)
    invalid = prepare_configuration(api, before, {**changes, "configuration": {"mode": "offline"}})
    assert invalid.approve(api)["status"] == "invalid"
    stale = prepare_configuration(api, before, {**changes, "configuration": before["values"]})
    pending = prepare_configuration(api, before, {**changes, "configuration": {}})
    assert checked(api.get(url)) == before
    assert (await consumer.call_tool(tool, {})).structured_content == {"result": "Stored A ready"}
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=api.headers, timeout=30,
    ) as second:
        after = pending.save(second)
    assert after["published"] and after["configured"] and after["values"] == {}
    assert after["revision"] != before["revision"]
    assert after["http_authentication"] == before["http_authentication"]
    outcome = stale.approve(api)
    assert outcome["status"] == "stale" and outcome["mutation"] == "not_started"
    assert checked(api.get(url)) == after
    assert (await consumer.call_tool(tool, {})).structured_content == {"result": "Stored A default"}


async def _review_replacement(
    api: httpx2.Client, consumer: Client[Any], tool: str, endpoint: str, status: dict[str, Any],
) -> None:
    candidate = status["candidate_revision_id"]
    active = status["active_revision_id"]
    assert candidate and candidate != active
    pair = {"candidate_revision_id": candidate, "expected_active_revision_id": active}
    review = checked(api.post(f"{endpoint}/revision/inspect", json=pair))
    assert review["blockers"] == []
    assert review["tools"] == {"added": [], "removed": [], "changed": []}
    assert (await consumer.call_tool(tool, {})).structured_content == {"result": "Stored A default"}
    dependencies = review["dependencies"]
    assert [item["action"] for item in dependencies["targets"]] == ["retain"]
    switched = checked(api.post(f"{endpoint}/revision/apply", json={
        **pair, "review_id": dependencies["review_id"], "http_authentication": {},
    }))
    assert switched["previous_active_revision_id"] == active
    assert switched["active_revision_id"] == candidate
    updated = checked(api.get(f"{endpoint}/revision/status"))
    assert updated["candidate_revision_id"] is None
    if "installation" in status:
        assert updated["installation"]["delivery_status"] == "current"
    else:
        assert "installation" not in updated
    assert (await consumer.call_tool(tool, {})).structured_content == {"result": "Stored B default"}


async def _replace_authored(
    api: httpx2.Client, author: Client[Any], access: Greeter, baseline: dict[str, str], bundle: dict[str, Any],
) -> None:
    with authoring(api):
        saved = (await author.call_tool(SAVE, {
            "draft_id": baseline["draft_id"], "expected_revision_id": baseline["revision_id"], **bundle,
        })).structured_content
        assert saved is not None
        report = (await author.call_tool(VALIDATE, {
            "draft_id": baseline["draft_id"], "revision_id": saved["revision_id"],
        })).structured_content
        assert report and report["status"] == "valid"
        endpoint = f"{CATALOG}/{access.identifier}"
        status = checked(api.get(f"{endpoint}/revision/status"))
        assert status["active_revision_id"] == baseline["revision_id"]
        assert status["candidate_revision_id"] == saved["revision_id"]
        await _review_replacement(api, access.consumer, access.tool, endpoint, status)


@pytest.mark.asyncio
async def test_installed_rollout_requires_review_and_withdraws_on_omission(runtime_endpoints: RuntimeEndpoints) -> None:
    generation = int(os.environ["UMBOD_TEST_INSTALLED_GENERATION"])
    receipt = Path(os.environ["UMBOD_TEST_INSTALLED_RECEIPT"])
    bearer = runtime_endpoints.bearer_token
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url, headers={"Authorization": f"Bearer {bearer}"}, timeout=30) as api,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        assert not sdk_authoring_enabled(api)
        rows = _inventory(api)
        installed = [item for item in rows if item.get("installation")]
        assert sorted(item["installation"]["directory"] for item in installed) == (
            ["greeter", "mixed"] if generation < 3 else []
        )
        rows = [item for item in installed if item["installation"]["directory"] == "greeter"]
        if generation == 1:
            row, = rows
            assert row["status"] == "unconfigured"
            connector_id = row["id"]
        else:
            baseline = json.loads(await asyncio.to_thread(receipt.read_text, encoding="utf-8"))
            connector_id = baseline["connector_id"]
        endpoint = f"{CATALOG}/{connector_id}"
        url = os.environ["UMBOD_TEST_MCP_B_URL"]
        admin_url = runtime_endpoints.admin_mcp_url
        bundle = json.loads(await asyncio.to_thread(receipt.with_name("greeter-bundle.json").read_text, encoding="utf-8"))
        async with (
            mcp_client(url, proxy_token(url, bearer, identity)) as consumer,
            mcp_client(admin_url, proxy_token(admin_url, bearer, identity)) as author,
        ):
            grants = await author.call_tool("admin_inspect", {"request": {
                "operation": "read_group_grants", "group_id": "admin",
            }})
            assert grants.structured_content is not None
            target = GroupTarget("admin", grants.structured_content["result"]["result"]["instance_id"])
            if generation > 1:
                assert target.instance_id == baseline["instance_id"]
            installed_access = Greeter(connector_id, consumer, target)
            tool = installed_access.tool
            if generation == 3:
                assert not rows
                assert tool not in {item.name for item in await consumer.list_tools()}
                denied = await consumer.call_tool(tool, {}, raise_on_error=False)
                assert denied.is_error and not denied.structured_content
                authored = Greeter(baseline["authored"], consumer, target)
                _assert_status(api, authored.identifier, "published")
                await authored.wait_direct()
                assert (await consumer.call_tool(authored.tool, {})).structured_content == {"result": "Stored B default"}
                authored_url = f"{CATALOG}/{authored.identifier}"
                checked(api.post(f"{authored_url}/unpublish"))
                _assert_status(api, authored.identifier, "unpublished")
                checked(api.post(f"{authored_url}/publish"))
                _assert_status(api, authored.identifier, "published")
                return
            row, = rows
            assert row["id"] == connector_id
            status = checked(api.get(f"{endpoint}/revision/status"))
            assert status["authoring_enabled"] is False
            assert status["installation"] == row["installation"] == {
                "distribution": "kind-greeter", "directory": "greeter", "delivery_generation": generation,
                "delivery_status": "current" if generation == 1 else "pending", "revision_enabled": True,
            }
            if generation == 1:
                assert not status["published"] and status["candidate_revision_id"] is None
                with authoring(api):
                    baseline = await _submit(author, bundle)
                assert baseline["authored"] != connector_id
                baseline.update(connector_id=connector_id, active_revision_id=status["active_revision_id"], instance_id=target.instance_id)
                authored = Greeter(baseline["authored"], consumer, target)
                for access in (installed_access, authored):
                    _publish(api, access.identifier)
                    await access.enable(api, author)
                    await _review_live_settings(api, consumer, access.tool, f"{CATALOG}/{access.identifier}")
                    await access.exercise_routes(api, author, "A")
                await asyncio.to_thread(receipt.write_text, json.dumps(baseline), encoding="utf-8")
            else:
                assert status["published"] and status["active_revision_id"] == baseline["active_revision_id"]
                authored = Greeter(baseline["authored"], consumer, target)
                for access in (installed_access, authored):
                    await access.wait_direct()
                    _assert_status(api, access.identifier, "published")
                await _review_replacement(api, consumer, tool, endpoint, status)
                await _replace_authored(api, author, authored, baseline, bundle)
                for access in (installed_access, authored):
                    await access.exercise_routes(api, author, "B")
