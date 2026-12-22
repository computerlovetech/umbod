import os
import re
import ssl
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client
from mcp.types import TextResourceContents

from tests.support.connector_grant_http import patch_connector_grants, register_group
from umbod.core.identity.portable import managed_id_from_permission_id
from live_runtime_tests.support.deletion import assert_action_receipt, delete_group, review_binding_removal
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.portable import (
    _CATALOG, _INVENTORY, _CREATE, _LIST, _READ, _SAVE, _VALIDATE, _SUBMIT, _DRAFT_TOOLS,
    _ADMIN_ISSUER, _SOURCE_FIXTURE, _CONFIGURATION_PROBE,
    configuration_changes, failure_code, portable_authoring_enabled, set_portable_authoring,
)

pytestmark = pytest.mark.live_unmapped_identity

async def listed_draft_tools(client: Client[Any]) -> set[str]:
    return {tool.name for tool in await client.list_tools()} & _DRAFT_TOOLS


def draft_tool_arguments(draft_id: str, revision_id: str, source: str) -> dict[str, dict[str, str]]:
    revision = {"draft_id": draft_id, "revision_id": revision_id}
    return {
        _CREATE: {"source": source},
        _LIST: {},
        _READ: {"draft_id": draft_id},
        _SAVE: {"draft_id": draft_id, "expected_revision_id": revision_id, "source": source},
        _VALIDATE: revision,
        _SUBMIT: revision,
    }


async def assert_draft_tools_hidden(
    client: Client[Any], arguments: dict[str, dict[str, str]], expected_code: str | None,
) -> None:
    assert await listed_draft_tools(client) == set()
    if expected_code is not None:
        for name, payload in arguments.items():
            assert failure_code(await client.call_tool(name, payload, raise_on_error=False)) == expected_code
        return
    unknown_name = "unknown_authoring_tool"
    unknown = await client.call_tool(unknown_name, {}, raise_on_error=False)
    assert unknown.is_error and unknown.structured_content is None
    for name, payload in arguments.items():
        denied = await client.call_tool(name, payload, raise_on_error=False)
        assert denied.is_error and denied.structured_content is None
        assert denied.content[0].text == unknown.content[0].text.replace(unknown_name, name)


def assert_anonymous_draft_tools_denied(url: str, arguments: dict[str, dict[str, str]]) -> None:
    requests = [
        ("tools/list", {}),
        *(("tools/call", {"name": name, "arguments": payload}) for name, payload in arguments.items()),
    ]
    with httpx2.Client(timeout=30, headers={"Accept": "application/json, text/event-stream"}) as anonymous:
        for index, (method, params) in enumerate(requests):
            denied = anonymous.post(url, json={"jsonrpc": "2.0", "id": index, "method": method, "params": params})
            assert denied.status_code == 401
            assert all(name not in denied.text for name in _DRAFT_TOOLS)


@pytest.mark.asyncio
async def test_portable_drafts_follow_admin_setting_without_reconnecting(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    member_token = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_token:
        pytest.skip("Requires the runner's signed personal-runtime phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with (
        httpx2.Client(
            base_url=runtime_endpoints.api_base_url,
            headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"},
            timeout=30,
        ) as admin,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        assert not portable_authoring_enabled(admin)
        public_url = runtime_endpoints.mcp_url
        admin_url = runtime_endpoints.admin_mcp_url
        admin_token = runtime_endpoints.bearer_token
        source = _SOURCE_FIXTURE.read_text(encoding="utf-8")
        missing = draft_tool_arguments(str(uuid4()), str(uuid4()), source)
        async with (
            mcp_client(admin_url, proxy_token(admin_url, admin_token, identity)) as author,
            mcp_client(admin_url, proxy_token(admin_url, member_token, identity)) as admin_member,
            mcp_client(public_url, proxy_token(public_url, admin_token, identity)) as public_admin,
            mcp_client(public_url, proxy_token(public_url, member_token, identity)) as public_member,
        ):
            await assert_draft_tools_hidden(author, missing, "portable_drafts_disabled")
            await assert_draft_tools_hidden(public_admin, missing, None)
            try:
                set_portable_authoring(admin, True)
                assert await listed_draft_tools(author) == _DRAFT_TOOLS
                guide = next(resource for resource in await author.list_resources()
                             if str(resource.uri) == "umbod://admin/portable-connectors/authoring")
                content, = await author.read_resource(str(guide.uri))
                assert isinstance(content, TextResourceContents)
                assert content.mime_type == "text/markdown" and "umbod_sdk.connectors" in content.text
                for topic in ("sdk", "http", "errors", "testing", "examples"):
                    uri = f"umbod://admin/portable-connectors/{topic}"
                    assert uri in content.text
                    page, = await author.read_resource(uri)
                    assert isinstance(page, TextResourceContents)
                    assert page.mime_type == "text/markdown" and page.text.startswith("# ")

                created = await author.call_tool(_CREATE, {"source": "def invalid(:\n"})
                assert not created.is_error
                assert created.structured_content is not None
                draft_id = created.structured_content["draft_id"]
                original = created.structured_content["revision_id"]
                arguments = draft_tool_arguments(draft_id, original, source)
                catalog_before = checked(admin.get(_INVENTORY))
                await assert_draft_tools_hidden(public_admin, arguments, None)
                await assert_draft_tools_hidden(public_member, arguments, None)
                await assert_draft_tools_hidden(admin_member, arguments, None)
                assert_anonymous_draft_tools_denied(admin_url, arguments)
                assert checked(admin.get(_INVENTORY)) == catalog_before

                saved = await author.call_tool(_SAVE, arguments[_SAVE])
                assert not saved.is_error
                assert saved.structured_content is not None
                replacement = saved.structured_content["revision_id"]
                assert replacement != original

                for revision_id, status in ((original, "invalid"), (replacement, "valid")):
                    validated = await author.call_tool(_VALIDATE, {
                        "draft_id": draft_id, "revision_id": revision_id,
                    })
                    assert not validated.is_error
                    report = validated.structured_content
                    assert report is not None
                    assert report["revision_id"] == revision_id
                    assert report["status"] == status
                    assert report["checks"]["handler_execution"] == "not_checked"
            finally:
                set_portable_authoring(admin, False)

            await assert_draft_tools_hidden(
                author, draft_tool_arguments(draft_id, replacement, source), "portable_drafts_disabled",
            )


def _extended_items_source(source: str) -> str:
    return source.replace(
        '"request_encoding": "form"', '"request_encoding": "multipart", "file_fields": {"image": "image/png"}',
    ).replace(
        'form_body={"name": "x"}',
        'multipart_body={"fields": {"name": "x"}, "files": {"image": {"filename": "x.png", "base64": "AA=="}}}',
    ).replace('    http_operations={', '''    http_operations={
        "fetch": {"target": "api", "method": "GET", "path": ["items"]},
        "refresh": {"target": "api", "method": "POST", "path": ["items", "refresh"]},''') + '''


@connector.tool(name="list_items", description="List items.", input_schema={"type": "object"})
async def list_items(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.call("fetch", path={}, query={})


@connector.tool(name="refresh_items", description="Refresh items.", input_schema={"type": "object"})
async def refresh_items(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.call("refresh", path={}, query={})
'''


async def _revision_operation(
    author: Client[Any], operation: str, connector: dict[str, str], **pair: str,
) -> dict[str, Any]:
    tool = "admin_apply" if operation == "apply_portable_revision" else "admin_inspect"
    response = await author.call_tool(tool, {"request": {"operation": operation, "connector": connector, **pair}})
    assert response.structured_content is not None
    return response.structured_content["result"]["result"]


async def _review_extension(
    author: Client[Any], admin: httpx2.Client, reference: dict[str, str], pair: dict[str, str], tokens: dict[str, str],
) -> None:
    comparison = await _revision_operation(author, "inspect_portable_revision", reference, **pair)
    assert comparison["disposition"] == "browser_review"
    assert comparison["runtime_checks"] == "not_run"
    assert comparison["http_targets"] == [{"target_id": "api", "action": "retain"}]
    assert set(comparison["added_http_operations"]) == {"fetch", "refresh"}
    assert comparison["changed_http_operations"] == ["change"]
    assert set(comparison["added_tools"]) == {"list_items", "refresh_items"}
    handoff = await _revision_operation(author, "apply_portable_revision", reference, **pair)
    assert handoff["status"] == "review_required" and handoff["connector"] == reference
    assert all(handoff[key] == value for key, value in pair.items())
    url = urlsplit(handoff["review_url"])
    assert url.path == "/admin/portable-connectors"
    query = parse_qs(url.query, strict_parsing=True, keep_blank_values=True)
    review_id, = query.pop("review_id")
    assert re.fullmatch("[0-9a-f]{64}", review_id)
    connector_id = str(managed_id_from_permission_id(reference["connector_id"]))
    assert query == {"connector": [connector_id], **{key: [value] for key, value in pair.items()}}
    endpoint = f"{_CATALOG}/{connector_id}"
    report = checked(admin.post(f"{endpoint}/revision/inspect", json=pair))
    dependencies = report["dependencies"]
    assert dependencies["review_id"] == review_id
    operations = {item["name"]: item for item in dependencies["operations"]}
    assert operations.keys() == {"change", "fetch", "refresh"}
    change = operations["change"]
    assert {"request_encoding", "file_fields"} <= set(change["changed_fields"])
    assert change["before"] == change["after"] == {"target": "api", "method": "PATCH", "path": "/items/{id}"}
    assert dependencies["targets"][0]["action"] == "retain"
    pending = await _revision_operation(author, "read_portable_revision_status", reference)
    assert pending["active_revision_id"] == pair["expected_active_revision_id"]
    assert pending["candidate_revision_id"] == pair["candidate_revision_id"]
    applied = checked(admin.post(f"{endpoint}/revision/apply", json={
        **pair, "review_id": review_id, "http_authentication": {},
    }))
    assert applied["active_revision_id"] == pair["candidate_revision_id"]
    status = await _revision_operation(author, "read_portable_revision_status", reference)
    assert status["published"] and status["connector"] == reference
    assert status["active_revision_id"] == pair["candidate_revision_id"]
    updated = checked(admin.get(f"{endpoint}/configuration"))
    assert updated["http_authentication"]["active_revision_id"] == pair["candidate_revision_id"]
    results = (comparison, handoff, report, pending, applied, status, updated)
    assert all(value not in str(results) for value in tokens.values())


async def _item_configuration(
    author: Client[Any], reference: dict[str, str], *operations: dict[str, object],
) -> dict[str, Any]:
    request: dict[str, object] = {"operation": "read_connector_configuration", "connector": reference}
    if operations:
        request.update(operation="update_connector_configuration", desired_state={"operations": list(operations)})
    response = await author.call_tool("admin_apply" if operations else "admin_inspect", {"request": request})
    assert response.structured_content is not None
    return response.structured_content["result"]["result"]


async def _check_item_capability_changes(
    author: Client[Any], admin: httpx2.Client, reference: dict[str, str], capabilities: str,
) -> None:
    state = await _item_configuration(author, reference)
    refresh = next(item for item in state["capabilities"] if item["capability_key"] == "refresh_items")
    override = "List, refresh and rename items."
    for mode, expected_state, description_change in (
        ("ask", "overridden", {"operation": "set_capability_description", "description": override}),
        ("direct", "system", {"operation": "use_system_capability_description"}),
    ):
        changed = await _item_configuration(author, reference, {
            "operation": "set_capability_invocation_policy", "capability_kind": "tool",
            "capability_key": refresh["capability_key"], "mode": mode,
            "expected_revision": refresh["invocation_policy"]["revision"],
        }, {**description_change, "expected_revision": state["capability_description"]["revision"]})
        state = await _item_configuration(author, reference)
        persisted = checked(admin.get(f"{capabilities}&include=description"))
        tools = {tool["name"]: tool for tool in persisted["tools"]}
        assert {name: tool["activation_status"] for name, tool in tools.items()} == {
            "rename": "enabled", "list_items": "enabled", "refresh_items": "disabled",
        }
        assert tools["refresh_items"]["invocation_mode"] == mode
        assert changed["capabilities"] == state["capabilities"]
        refresh = next(item for item in state["capabilities"] if item["capability_key"] == "refresh_items")
        assert refresh["activation_status"] == "disabled"
        assert refresh["invocation_policy"] == {"mode": mode, "revision": tools["refresh_items"]["policy_revision"]}
        description = persisted["description"]
        assert changed["capability_description"] == state["capability_description"] == description["override"]
        assert description["override"]["state"] == expected_state
        assert description["effective_description"] == description_change.get("description", description["base_description"])


async def _extend_published_items(
    author: Client[Any], admin: httpx2.Client, draft_id: str, receipt: dict[str, Any], source: str, tokens: dict[str, str],
) -> None:
    reference = {"connector_kind": "portable", "connector_id": receipt["connector_id"]}
    connector_id = managed_id_from_permission_id(reference["connector_id"])
    capabilities = f"{_CATALOG}/{connector_id}/capabilities?include=tools"
    checked(admin.patch(capabilities, json={"operations": [{
        "operation": "set_capability_activation", "capability_kind": "tool",
        "capability_key": "rename", "activation_status": "enabled",
    }]}))
    group_id = f"finance-{uuid4().hex}"
    capability = {"connector_id": reference["connector_id"], "capability_kind": "tool", "capability_key": "rename"}
    added = {**capability, "capability_key": "list_items"}
    register_group(admin, group_id)
    try:
        patch_connector_grants(admin, group_id, {"capabilities": [{**capability, "permission_status": "enabled"}]})
        saved = await author.call_tool(_SAVE, {
            "draft_id": draft_id, "expected_revision_id": receipt["revision_id"], "source": _extended_items_source(source),
        })
        assert saved.structured_content is not None
        pair = {
            "expected_active_revision_id": receipt["revision_id"],
            "candidate_revision_id": saved.structured_content["revision_id"],
        }
        await _review_extension(author, admin, reference, pair, tokens)
        tools = checked(admin.get(capabilities))["tools"]
        assert {tool["name"]: tool["activation_status"] for tool in tools} == {
            "rename": "enabled", "list_items": "disabled", "refresh_items": "disabled",
        }
        activated = await _item_configuration(author, reference, {
            "operation": "set_capability_activation", "capability_kind": "tool",
            "capability_key": added["capability_key"], "activation_status": "enabled",
        })
        assert {item["capability_key"] for item in activated["capabilities"]
                if item["activation_status"] == "enabled"} == {"rename", "list_items"}
        await author.call_tool("admin_apply", {"request": {
            "operation": "update_group_permissions", "group_id": group_id,
            "capabilities": [{"capability": added, "permission_status": "enabled"}],
        }})
        grants_url = "/api/admin/permissions/group-grants"
        grants = checked(admin.get(grants_url, params={"group_id": group_id}))["grants"]
        for item in (capability, added):
            assert {"resource": {"kind": "connector_capability", **item}, "action": "use"} in grants
        await _check_item_capability_changes(author, admin, reference, capabilities)
        assert checked(admin.get(grants_url, params={"group_id": group_id}))["grants"] == grants
    finally:
        patch_connector_grants(admin, group_id, {"capabilities": [
            {**item, "permission_status": "disabled"} for item in (capability, added)
        ]})
        delete_group(admin, group_id)


@pytest.mark.asyncio
async def test_submitted_http_operations_survive_admin_mcp_to_api_publication(runtime_endpoints: RuntimeEndpoints) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the runner's signed personal-runtime phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    source = _SOURCE_FIXTURE.with_name("items.py").read_text(encoding="utf-8").replace(
        '"request_schema":', '"request_encoding": "form", "request_schema":',
    ).replace("json_body=", "form_body=")
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url,
                     headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=30) as admin,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        admin_url = runtime_endpoints.admin_mcp_url
        async with mcp_client(admin_url, proxy_token(admin_url, runtime_endpoints.bearer_token, identity)) as author:
            set_portable_authoring(admin, True)
            try:
                created = await author.call_tool(_CREATE, {"source": source})
                assert created.structured_content is not None
                submitted = await author.call_tool(_SUBMIT, {
                    key: created.structured_content[key] for key in ("draft_id", "revision_id")
                })
                receipt = submitted.structured_content
                assert receipt is not None and receipt["status"] == "inactive"
                connector = f"{_CATALOG}/{managed_id_from_permission_id(receipt['connector_id'])}"
                configuration_url = f"{connector}/configuration"
                form = checked(admin.get(configuration_url))
                saved_form = checked(admin.put(configuration_url, json={**configuration_changes(form), "configuration": {}}))
                slots = {"key": "X-API-Key", "secret": "X-API-Secret"}
                assert saved_form["http_authentication"]["targets"][0]["token_headers"] == slots
                inspected = await author.call_tool("admin_inspect", {"request": {
                    "operation": "read_connector_configuration",
                    "connector": {"connector_kind": "portable", "connector_id": receipt["connector_id"]},
                }})
                assert inspected.structured_content is not None
                assert inspected.structured_content["result"]["result"]["setup"]["token_headers"] == {"api": slots}
                await _review_http_setup(author, receipt, {"origin": "https://items.example", "authentication_type": "header_token"}, "api", slots, {})
                tokens = {slot: f"kind-{slot}-not-for-egress" for slot in slots}
                approved = checked(admin.get(configuration_url))
                replacement = configuration_changes(approved, api={
                    "origin": "https://items.example", "authentication_type": "header_token", "header_tokens": tokens,
                })
                rotated = checked(admin.put(configuration_url, json=replacement))
                assert checked(admin.get(configuration_url)) == rotated
                assert all(value not in str(rotated) for value in tokens.values())
                assert admin.post(f"{connector}/publish").status_code == 200
                try:
                    assert checked(admin.get(f"{connector}/runtime"))["ready"]
                    await _extend_published_items(author, admin, created.structured_content["draft_id"], receipt, source, tokens)
                    updated = checked(admin.get(configuration_url))
                    retained, = updated["http_authentication"]["targets"]
                    assert retained["token_headers"] == slots
                    assert retained["authentication"] == rotated["http_authentication"]["targets"][0]["authentication"]
                    assert updated["values"] == rotated["values"]
                    assert checked(admin.get(f"{connector}/runtime"))["ready"]
                finally:
                    assert admin.post(f"{connector}/unpublish").status_code == 200
            finally:
                set_portable_authoring(admin, False)


@pytest.mark.asyncio
async def test_portable_http_target_binding_is_required_to_publish(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the runner's signed personal-runtime phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    source = _SOURCE_FIXTURE.read_text(encoding="utf-8").replace(
        'configuration={"type": "object",', 'configuration={"type": "object", "additionalProperties": False,',
    ).replace(
        '    result = await context.request_status("tracker", path=["projects", configuration["project"]], query=[])\n'
        '    if result.get("status") == 200:', '    if configuration["project"] in ("kind", "approved"):',
    ).replace(
        '"tracker": "Read and create project issues"',
        '"tracker": {"description": "Read and create project issues", "authentication": "bearer"}',
    )
    with (
        httpx2.Client(base_url=runtime_endpoints.api_base_url,
                     headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=30) as admin,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        assert not portable_authoring_enabled(admin)
        admin_url = runtime_endpoints.admin_mcp_url
        async with mcp_client(admin_url, proxy_token(admin_url, runtime_endpoints.bearer_token, identity)) as author:
            set_portable_authoring(admin, True)
            try:
                created = await author.call_tool(_CREATE, {"source": source})
                assert created.structured_content is not None
                receipt = await author.call_tool(_SUBMIT, {
                    key: created.structured_content[key] for key in ("draft_id", "revision_id")
                })
                assert receipt.structured_content is not None
                assert receipt.structured_content["status"] == "inactive"
                connector_id = managed_id_from_permission_id(receipt.structured_content["connector_id"])
                connector = f"{_CATALOG}/{connector_id}"
                revision_id = receipt.structured_content["revision_id"]
                configuration_url = f"{connector}/configuration"
                form = checked(admin.get(configuration_url))
                assert form["http_authentication"] == {
                    "active_revision_id": revision_id,
                    "targets": [{
                        "target_id": "tracker", "description": "Read and create project issues",
                        "token_headers": {}, "authentication_requirement": "bearer", "scopes": [], "authentication": None,
                    }],
                }
                saved = checked(admin.put(configuration_url, json={
                    **configuration_changes(form), "configuration": {"project": "kind"},
                }))
                assert saved["configured"]
                assert admin.post(f"{connector}/publish").status_code == 409
                runtime = checked(admin.get(f"{connector}/runtime"))
                assert not any(runtime[key] for key in ("supported", "published", "ready", "can_publish"))
                assert runtime["diagnostic"] == "missing_http_authentication"

                metadata = {"origin": "https://tracker.example", "authentication_type": "bearer"}
                payload = {**metadata, "bearer_token": "kind-portable-bearer-not-for-egress"}
                invalid = admin.put(configuration_url, json=configuration_changes(
                    saved, tracker={**payload, "origin": "http://tracker.example"},
                ))
                assert invalid.status_code == 422
                assert invalid.json() == {"detail": {"code": "invalid_portable_request"}}
                bound = checked(admin.put(configuration_url, json=configuration_changes(saved, tracker=payload)))
                assert checked(admin.get(configuration_url)) == bound
                assert bound["http_authentication"]["targets"][0]["authentication"] == metadata
                assert bound["values"] == {"project": "kind"}
                assert admin.post(f"{connector}/publish").status_code == 200
                assert checked(admin.get(f"{connector}/runtime"))["ready"]

                mismatch = configuration_changes(bound, tracker={**metadata, "authentication_type": "none"})
                assert admin.put(configuration_url, json=mismatch).status_code == 422
                assert checked(admin.get(configuration_url)) == bound
                provider = {
                    "origin": metadata["origin"], "authentication_type": "oauth2",
                    "token_endpoint": "https://login.example/oauth/token", "scopes": ["issues.read"],
                }
                client = {"client_id": "kind-private-client", "client_secret": "kind-private-secret"}
                replacement = configuration_changes(bound, tracker={**provider, **client})
                rotated = checked(admin.put(configuration_url, json=replacement))
                assert checked(admin.get(configuration_url)) == rotated
                updated = rotated["http_authentication"]
                assert updated["active_revision_id"] == revision_id and updated["targets"][0]["authentication"] == provider
                assert all(value not in str(rotated) for value in client.values())
                inspect_bindings = {"request": {
                    "operation": "read_connector_configuration",
                    "connector": {"connector_kind": "portable", "connector_id": receipt.structured_content["connector_id"]},
                }}
                inspected = await author.call_tool("admin_inspect", inspect_bindings)
                assert inspected.structured_content is not None
                report = inspected.structured_content["result"]["result"]
                assert report["active_revision_id"] == revision_id and report["bindings_ready"]
                binding, = report["targets"]
                assert binding["target"] == {"kind": "http", "target_id": "tracker"}
                assert binding["binding"]["metadata"] == {"authentication_type": "oauth2"}
                assert all(value not in repr(inspected) for value in (*client.values(), provider["origin"], provider["token_endpoint"]))
                assert checked(admin.get(f"{connector}/runtime"))["ready"]
                reference = inspect_bindings["request"]["connector"]
                version = binding["binding"]["version"]
                identity_fields = {"connector": reference, "target": binding["target"]}
                await assert_action_receipt(author, {
                    "operation": "update_connector_configuration", "connector": reference,
                    "delete_portable_target_binding": {
                        "target": binding["target"], "expected_active_revision_id": revision_id,
                        "expected_binding_version": version,
                    },
                }, {**identity_fields, "active_revision_id": revision_id, "binding_version": version}, identity_fields)
                cleared = checked(admin.get(configuration_url))
                assert cleared["http_authentication"]["targets"][0]["authentication"] is None
                assert cleared["values"] == {"project": "kind"}
                revoked = checked(admin.get(f"{connector}/runtime"))
                assert revoked["published"] and not revoked["ready"]
                removed = await author.call_tool("admin_inspect", inspect_bindings)
                assert removed.structured_content is not None
                assert removed.structured_content["result"]["result"]["targets"][0]["binding"] == {"status": "missing"}
                assert revoked["diagnostic"] == "missing_http_authentication"
                assert admin.post(f"{connector}/unpublish").status_code == 200
                await _review_http_setup(author, receipt.structured_content, metadata, "tracker", {}, {"project": "approved"})
                approved = checked(admin.get(configuration_url))
                assert approved["values"] == {"project": "approved"}
                assert approved["http_authentication"]["targets"][0]["authentication"] == metadata
                review_binding_removal(admin, str(connector_id), approved, "tracker", {"project": "kind"})
                final = checked(admin.get(configuration_url))
                assert final["values"] == {"project": "kind"}
                assert final["http_authentication"]["targets"][0]["authentication"] is None
            finally:
                set_portable_authoring(admin, False)


async def _review_http_setup(
    author: Client[Any], receipt: dict[str, Any], metadata: dict[str, str], target: str, token_headers: dict[str, str],
    settings: dict[str, str],
) -> None:
    prepared = await author.call_tool("admin_apply", {"request": {
        "operation": "update_connector_configuration",
        "proposal": {
            "operation": "configure", "connector": {"connector_kind": "portable", "connector_id": receipt["connector_id"]},
            "expected_revision": receipt["active_revision_id"],
            "configuration": {"http_targets": [{"target_id": target, **metadata}], "settings": settings},
            "idempotency_key": str(uuid4()),
        },
    }})
    assert prepared.structured_content is not None
    assert prepared.structured_content["result"]["operation"] == "update_connector_configuration"
    proposal = prepared.structured_content["result"]["result"]
    setup_id = proposal["setup_id"]
    origin = proposal["review_url"].removesuffix(f"/setup/{setup_id}")
    path = f"/api/admin/connector-proposals/{setup_id}"
    headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin", "X-Umbod-Web-Request": "1"}
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
        browser.headers["Authorization"] = f'Bearer {os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]}'
        assert browser.get(path).status_code == 404
        assert browser.post(f"{path}/cancel").status_code == 404
        browser.headers["Authorization"] = f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'
        review = browser.get(path)
        assert checked(review)["status"] == "waiting_for_user"
        assert review.headers["cache-control"] == "no-store"
        assert browser.post(f"{path}/cancel", headers={"Origin": "https://foreign.example"}).status_code == 404
        [review_target] = checked(review)["http_targets"]
        assert review_target["target_id"] == target
        assert review_target["token_headers"] == token_headers
        credentials = (
            {"header_tokens": {slot: f"kind-review-{slot}" for slot in token_headers}}
            if token_headers else {"bearer_token": "kind-review-only"}
        )
        connector_id = str(managed_id_from_permission_id(receipt["connector_id"]))
        targets = {target: {**metadata, **credentials}}
        if settings:
            configuration_url = f"{_CATALOG}/{connector_id}/configuration"
            previous = checked(browser.get(configuration_url))
            rejected = browser.post(f"{path}/approve", json={
                "http_targets": targets, "configuration": {"project": "rejected"},
            })
            assert rejected.status_code == 422
            assert "kind-review-only" not in rejected.text
            assert checked(browser.get(configuration_url)) == previous
            assert checked(browser.get(path)) == checked(review)
        approved = browser.post(f"{path}/approve", json={"http_targets": targets, "configuration": settings})
        assert checked(approved) == {"status": "ready", "connector_id": connector_id}
    status = await author.call_tool("admin_inspect", {"request": {
        "operation": "read_setup", "setup_id": setup_id,
    }})
    assert status.structured_content is not None
    assert status.structured_content["result"]["result"]["status"] == "ready"


async def _find_listed_draft(client: Client[Any], draft_id: str) -> dict[str, Any]:
    arguments: dict[str, int | str] = {"limit": 1}
    after_draft_id = ""
    while True:
        listed = await client.call_tool(_LIST, arguments)
        page = listed.structured_content
        assert page is not None
        for draft in page["drafts"]:
            assert "source" not in draft
            if draft["draft_id"] == draft_id:
                return draft
        cursor = page["next_after_draft_id"]
        assert cursor is not None, "Shared draft was not discoverable"
        assert cursor > after_draft_id
        after_draft_id = cursor
        arguments["after_draft_id"] = after_draft_id


async def _submit_shared_configuration_probe(admin: Client[Any], other_admin: Client[Any], source: str) -> str:
    created = await admin.call_tool(_CREATE, {"source": source})
    assert created.structured_content is not None
    original_revision = created.structured_content["revision_id"]
    metadata = await _find_listed_draft(other_admin, created.structured_content["draft_id"])
    draft_id = metadata["draft_id"]
    creator = {"issuer": _ADMIN_ISSUER, "subject": "kind-ci"}
    editor = {"issuer": _ADMIN_ISSUER, "subject": "kind-ci-b"}
    assert metadata == {
        "draft_id": draft_id,
        "visibility": "shared",
        "head_revision_id": original_revision,
        "source_sha256": sha256(source.encode("utf-8")).hexdigest(),
        "created_by": creator,
        "head_authored_by": creator,
        "validation": None,
    }
    read = await other_admin.call_tool(_READ, {"draft_id": draft_id})
    initial_head = read.structured_content
    assert initial_head is not None
    assert initial_head == {**metadata, "source": source}

    replacement_source = source.replace('name="probe"', 'name="later_probe"')
    advanced = await other_admin.call_tool(_SAVE, {
        "draft_id": draft_id, "expected_revision_id": initial_head["head_revision_id"],
        "source": replacement_source,
    })
    assert advanced.structured_content is not None
    replacement_revision = advanced.structured_content["revision_id"]
    assert replacement_revision != original_revision
    validation = await other_admin.call_tool(_VALIDATE, {"draft_id": draft_id, "revision_id": replacement_revision})
    assert validation.structured_content is not None
    assert validation.structured_content["revision_id"] == replacement_revision
    assert validation.structured_content["status"] == "valid"

    updated_metadata = {
        **metadata,
        "head_revision_id": replacement_revision,
        "source_sha256": sha256(replacement_source.encode("utf-8")).hexdigest(),
        "head_authored_by": editor,
        "validation": {"status": "valid", "profile_id": validation.structured_content["profile_id"]},
    }
    read_by_creator = await admin.call_tool(_READ, {"draft_id": draft_id})
    assert read_by_creator.structured_content == {**updated_metadata, "source": replacement_source}
    assert await _find_listed_draft(admin, draft_id) == updated_metadata

    revision = {"draft_id": draft_id, "revision_id": original_revision}
    submitted = await other_admin.call_tool(_SUBMIT, revision)
    assert submitted.structured_content is not None
    assert submitted.structured_content["status"] == "inactive"
    assert submitted.structured_content["revision_id"] == original_revision
    connector_id = str(managed_id_from_permission_id(submitted.structured_content["connector_id"]))
    repeated = await admin.call_tool(_SUBMIT, revision)
    assert repeated.structured_content == submitted.structured_content
    return connector_id


@pytest.mark.asyncio
async def test_admin_can_configure_submitted_portable_connector_after_disabling_mcp_creation(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the runner's signed personal-runtime phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    admin_token = runtime_endpoints.bearer_token
    other_token = os.environ["UMBOD_TEST_BEARER_TOKEN_B"]
    mcp_url = runtime_endpoints.admin_mcp_url
    source = _CONFIGURATION_PROBE.read_text(encoding="utf-8").replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        'if configuration["mode"] == "preview":\n'
        '        return ConfigurationCheckResult.valid()\n'
        '    return ConfigurationCheckResult.invalid(message="Preview only.")',
    )
    with (
        httpx2.Client(
            base_url=runtime_endpoints.api_base_url,
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=30,
        ) as admin_api,
        httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        async with (
            mcp_client(mcp_url, proxy_token(mcp_url, admin_token, identity)) as admin,
            mcp_client(mcp_url, proxy_token(mcp_url, other_token, identity)) as other_admin,
        ):
            assert not portable_authoring_enabled(admin_api)
            try:
                set_portable_authoring(admin_api, True)
                assert await listed_draft_tools(other_admin) == _DRAFT_TOOLS

                connector_id = await _submit_shared_configuration_probe(admin, other_admin, source)
            finally:
                set_portable_authoring(admin_api, False)

            summary = next(
                entry for entry in checked(admin_api.get(_INVENTORY))["items"][0]["connectors"]
                if entry["id"] == connector_id
            )
            assert summary["display_name"] == "Configuration probe"
            assert summary["status"] == "inactive"
            assert summary["configured"] is False
            assert checked(admin_api.get(f"{_CATALOG}/{connector_id}/capabilities?include=tools")) == {
                "connector_kind": "portable", "connector_id": str(connector_id),
                "tools_status": "available", "discovered_at": None,
                "tools": [{
                    "name": "probe", "title": "probe", "output_schema": None,
                    "activation_status": "disabled", "invocation_mode": "direct", "policy_revision": 0,
                    "description": "Detect accidental execution of the inactive connector.",
                    "input_schema": {"type": "object", "additionalProperties": False},
                }],
            }
            configuration_url = f"{_CATALOG}/{connector_id}/configuration"
            detail = checked(admin_api.get(configuration_url))
            assert detail["resource"] == {"kind": "portable", "id": summary["id"]}
            assert detail["display_name"] == summary["display_name"]
            assert not detail["configured"]
            assert detail["values"] == {}
            fields = detail["schema"]["properties"]
            assert fields["workspace"]["title"] == "Workspace"
            assert "workspace" in detail["schema"]["required"]
            assert fields["mode"]["enum"] == ["preview", "review"]

            rejected = admin_api.put(configuration_url, json={
                **configuration_changes(detail), "configuration": {"workspace": "kind-probe", "mode": "review"},
            })
            assert rejected.status_code == 422
            assert checked(admin_api.get(configuration_url)) == detail

            configuration = {"workspace": "kind-probe", "mode": "preview"}
            saved = checked(admin_api.put(configuration_url, json={**configuration_changes(detail), "configuration": configuration}))
            assert saved["values"] == configuration
            assert saved["configured"] is True
            assert saved["revision"] != detail["revision"]
            assert checked(admin_api.get(configuration_url)) == saved
