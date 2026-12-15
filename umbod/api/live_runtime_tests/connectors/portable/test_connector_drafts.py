import os
import ssl
from hashlib import sha256
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastmcp import Client
from mcp.types import TextResourceContents

from umbod.core.identity.portable import managed_id_from_permission_id
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.portable import (
    _SETTINGS, _CATALOG, _INVENTORY, _CREATE, _LIST, _READ, _SAVE, _VALIDATE, _SUBMIT, _DRAFT_TOOLS,
    _ADMIN_ISSUER, _SOURCE_FIXTURE, _CONFIGURATION_PROBE, failure_code,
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
    with httpx.Client(timeout=30, headers={"Accept": "application/json, text/event-stream"}) as anonymous:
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
        httpx.Client(
            base_url=runtime_endpoints.api_base_url,
            headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"},
            timeout=30,
        ) as admin,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        assert checked(admin.get(_SETTINGS)) == {"enabled": False}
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
                assert checked(admin.patch(_SETTINGS, json={"enabled": True})) == {"enabled": True}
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
                assert checked(admin.patch(_SETTINGS, json={"enabled": False})) == {"enabled": False}

            await assert_draft_tools_hidden(
                author, draft_tool_arguments(draft_id, replacement, source), "portable_drafts_disabled",
            )


@pytest.mark.asyncio
async def test_submitted_http_operations_survive_admin_mcp_to_api_publication(runtime_endpoints: RuntimeEndpoints) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the runner's signed personal-runtime phase")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    source = _SOURCE_FIXTURE.with_name("items.py").read_text(encoding="utf-8").replace(
        '"request_schema":', '"request_encoding": "form", "request_schema":',
    ).replace("json_body=", "form_body=")
    with (
        httpx.Client(base_url=runtime_endpoints.api_base_url,
                     headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=30) as admin,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        admin_url = runtime_endpoints.admin_mcp_url
        async with mcp_client(admin_url, proxy_token(admin_url, runtime_endpoints.bearer_token, identity)) as author:
            assert checked(admin.patch(_SETTINGS, json={"enabled": True})) == {"enabled": True}
            try:
                created = await author.call_tool(_CREATE, {"source": source})
                assert created.structured_content is not None
                submitted = await author.call_tool(_SUBMIT, {
                    key: created.structured_content[key] for key in ("draft_id", "revision_id")
                })
                receipt = submitted.structured_content
                assert receipt is not None and receipt["status"] == "inactive"
                connector = f"{_CATALOG}/{managed_id_from_permission_id(receipt['connector_id'])}"
                checked(admin.put(f"{connector}/configuration", json={"configuration": {}}))
                authentication = f"{connector}/http-authentication"
                slots = {"key": "X-API-Key", "secret": "X-API-Secret"}
                assert checked(admin.get(authentication))["targets"][0]["token_headers"] == slots
                inspected = await author.call_tool("admin_inspect", {"request": {
                    "operation": "inspect_existing",
                    "connector": {"connector_kind": "portable", "connector_id": receipt["connector_id"]},
                }})
                assert inspected.structured_content is not None
                assert inspected.structured_content["result"]["result"]["token_headers"] == {"api": slots}
                await _review_http_setup(author, receipt, {"origin": "https://items.example", "authentication_type": "header_token"}, "api", slots)
                tokens = {slot: f"kind-{slot}-not-for-egress" for slot in slots}
                assert admin.put(f"{authentication}/api", json={
                    "expected_active_revision_id": receipt["revision_id"],
                    "origin": "https://items.example", "authentication_type": "header_token", "header_tokens": tokens,
                }).status_code == 204
                metadata = admin.get(authentication).text
                assert all(value not in metadata for value in tokens.values())
                assert admin.post(f"{connector}/publish").status_code == 200
                try:
                    assert checked(admin.get(f"{connector}/runtime"))["ready"]
                    saved = await author.call_tool(_SAVE, {
                        "draft_id": created.structured_content["draft_id"], "expected_revision_id": receipt["revision_id"],
                        "source": source.replace(
                            '"request_encoding": "form"', '"request_encoding": "multipart", "file_fields": {"image": "image/png"}',
                        ).replace(
                            'form_body={"name": "x"}',
                            'multipart_body={"fields": {"name": "x"}, "files": {"image": {"filename": "x.png", "base64": "AA=="}}}',
                        ),
                    })
                    assert saved.structured_content is not None
                    pair = {
                        "expected_active_revision_id": receipt["revision_id"],
                        "candidate_revision_id": saved.structured_content["revision_id"],
                    }
                    report = checked(admin.post(f"{connector}/revision/inspect", json=pair))
                    dependencies = report["dependencies"]
                    change, = dependencies["operations"]
                    assert change["name"] == "change"
                    assert change["before"] == change["after"] == {"target": "api", "method": "PATCH", "path": "/items/{id}"}
                    assert dependencies["targets"][0]["action"] == "retain"
                    applied = checked(admin.post(f"{connector}/revision/apply", json={
                        **pair, "review_id": dependencies["review_id"], "http_authentication": {},
                    }))
                    assert applied["active_revision_id"] == pair["candidate_revision_id"]
                    updated = checked(admin.get(authentication))
                    assert updated["active_revision_id"] == pair["candidate_revision_id"]
                    assert updated["targets"][0]["token_headers"] == slots
                    assert checked(admin.get(f"{connector}/runtime"))["ready"]
                    assert all(value not in str((updated, report, applied)) for value in tokens.values())
                finally:
                    assert admin.post(f"{connector}/unpublish").status_code == 200
            finally:
                assert checked(admin.patch(_SETTINGS, json={"enabled": False})) == {"enabled": False}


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
        '    if result.get("status") == 200:', '    if configuration.get("project"):',
    ).replace(
        '"tracker": "Read and create project issues"',
        '"tracker": {"description": "Read and create project issues", "authentication": "bearer"}',
    )
    with (
        httpx.Client(base_url=runtime_endpoints.api_base_url,
                     headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=30) as admin,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        assert checked(admin.get(_SETTINGS)) == {"enabled": False}
        admin_url = runtime_endpoints.admin_mcp_url
        async with mcp_client(admin_url, proxy_token(admin_url, runtime_endpoints.bearer_token, identity)) as author:
            assert checked(admin.patch(_SETTINGS, json={"enabled": True})) == {"enabled": True}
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
                authentication_url = f"{connector}/http-authentication"
                target_url = f"{authentication_url}/tracker"
                assert checked(admin.get(authentication_url)) == {
                    "active_revision_id": revision_id,
                    "targets": [{
                        "target_id": "tracker", "description": "Read and create project issues",
                        "token_headers": {}, "authentication_requirement": "bearer", "scopes": [], "authentication": None,
                    }],
                }
                saved = checked(admin.put(f"{connector}/configuration", json={"configuration": {"project": "kind"}}))
                assert saved["connector"]["configured"]
                assert admin.post(f"{connector}/publish").status_code == 409
                runtime = checked(admin.get(f"{connector}/runtime"))
                assert not any(runtime[key] for key in ("supported", "published", "ready", "can_publish"))
                assert runtime["diagnostic"] == "missing_http_authentication"

                metadata = {"origin": "https://tracker.example", "authentication_type": "bearer"}
                payload = {
                    "expected_active_revision_id": revision_id, **metadata,
                    "bearer_token": "kind-portable-bearer-not-for-egress",
                }
                invalid = admin.put(target_url, json={**payload, "origin": "http://tracker.example"})
                assert invalid.status_code == 422
                assert invalid.json() == {"detail": {"code": "invalid_portable_request"}}
                assert admin.put(target_url, json=payload).status_code == 204
                assert checked(admin.get(authentication_url))["targets"][0]["authentication"] == metadata
                assert checked(admin.get(f"{connector}/configuration"))["configuration"] == {"project": "kind"}
                assert admin.post(f"{connector}/publish").status_code == 200
                assert checked(admin.get(f"{connector}/runtime"))["ready"]

                assert admin.put(target_url, json={
                    "expected_active_revision_id": revision_id, **metadata, "authentication_type": "none",
                }).status_code == 422
                assert checked(admin.get(authentication_url))["targets"][0]["authentication"] == metadata
                provider = {
                    "origin": metadata["origin"], "authentication_type": "oauth2",
                    "token_endpoint": "https://login.example/oauth/token", "scopes": ["issues.read"],
                }
                client = {"client_id": "kind-private-client", "client_secret": "kind-private-secret"}
                assert admin.put(target_url, json={
                    "expected_active_revision_id": revision_id, **provider, **client,
                }).status_code == 204
                updated = checked(admin.get(authentication_url))
                assert updated["active_revision_id"] == revision_id and updated["targets"][0]["authentication"] == provider
                assert all(value not in str(updated) for value in client.values())
                assert checked(admin.get(f"{connector}/runtime"))["ready"]
                assert admin.delete(target_url, params={"expected_active_revision_id": revision_id}).status_code == 204
                revoked = checked(admin.get(f"{connector}/runtime"))
                assert revoked["published"] and not revoked["ready"]
                assert revoked["diagnostic"] == "missing_http_authentication"
                assert admin.post(f"{connector}/unpublish").status_code == 200
                await _review_http_setup(author, receipt.structured_content, metadata, "tracker", {})
            finally:
                assert checked(admin.patch(_SETTINGS, json={"enabled": False})) == {"enabled": False}


async def _review_http_setup(
    author: Client[Any], receipt: dict[str, Any], metadata: dict[str, str], target: str, token_headers: dict[str, str],
) -> None:
    prepared = await author.call_tool("admin_apply", {"request": {
        "operation": "prepare_connector_setup",
        "proposal": {
            "operation": "configure", "connector": {"connector_kind": "portable", "connector_id": receipt["connector_id"]},
            "expected_revision": receipt["active_revision_id"],
            "configuration": {"http_targets": [{"target_id": target, **metadata}]},
            "idempotency_key": str(uuid4()),
        },
    }})
    assert prepared.structured_content is not None
    assert prepared.structured_content["result"]["operation"] == "prepare_connector_setup"
    proposal = prepared.structured_content["result"]["result"]
    setup_id = proposal["setup_id"]
    origin = proposal["review_url"].removesuffix(f"/setup/{setup_id}")
    path = f"/api/admin/connector-proposals/{setup_id}"
    headers = {"Origin": origin, "Sec-Fetch-Site": "same-origin", "X-Umbod-Web-Request": "1"}
    with httpx.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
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
        approved = browser.post(f"{path}/approve", json={
            "http_targets": {target: {**metadata, **credentials}}, "configuration": {},
        })
        assert checked(approved) == {"status": "ready", "connector_id": str(managed_id_from_permission_id(receipt["connector_id"]))}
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
    source = _CONFIGURATION_PROBE.read_text(encoding="utf-8")
    with (
        httpx.Client(
            base_url=runtime_endpoints.api_base_url,
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=30,
        ) as admin_api,
        httpx.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30) as identity,
    ):
        async with (
            mcp_client(mcp_url, proxy_token(mcp_url, admin_token, identity)) as admin,
            mcp_client(mcp_url, proxy_token(mcp_url, other_token, identity)) as other_admin,
        ):
            assert checked(admin_api.get(_SETTINGS)) == {"enabled": False}
            try:
                assert checked(admin_api.patch(_SETTINGS, json={"enabled": True})) == {"enabled": True}
                assert await listed_draft_tools(other_admin) == _DRAFT_TOOLS

                connector_id = await _submit_shared_configuration_probe(admin, other_admin, source)
            finally:
                assert checked(admin_api.patch(_SETTINGS, json={"enabled": False})) == {"enabled": False}

            summary = next(
                entry for entry in checked(admin_api.get(_INVENTORY))["portable"]["connectors"]
                if entry["connector_id"] == connector_id
            )
            assert summary["name"] == "Configuration probe"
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
            assert detail["connector"] == summary
            assert detail["configuration"] is None
            fields = {field["name"]: field for field in detail["fields"]}
            assert fields["workspace"]["label"] == "Workspace"
            assert fields["workspace"]["required"] is True
            assert fields["mode"]["choices"] == ["preview", "review"]

            configuration = {"workspace": "kind-probe", "mode": "preview"}
            saved = checked(admin_api.put(configuration_url, json={"configuration": configuration}))
            assert saved["configuration"] == configuration
            assert saved["connector"]["configured"] is True
            assert saved["connector"]["status"] == "inactive"
            assert checked(admin_api.get(configuration_url)) == saved
