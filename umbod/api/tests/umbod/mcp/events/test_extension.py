import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastmcp.server.auth import AccessToken
from fastmcp.utilities.json_schema import compress_schema
from fastmcp.utilities.pagination import CursorState
from jsonschema import Draft202012Validator, FormatChecker

from tests.support.provider_group_mappings import reset_mappings, set_mappings
from tests.support.system_settings import save_raw_settings
from tests.umbod.mcp.test_http_transport import HEADERS, INITIALIZE, rpc_result
from tests.umbod.mcp.test_public_group_membership import build_test_server
from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceGroupAccess
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.messaging.routed_declarations import ROUTED_EVENTS
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.core.system_settings import UpdateMcpFilesystemSettings, create_system_settings_service
from umbod.core.system_settings.provider_group_mappings import ProviderGroupMapping, create_provider_group_mappings_service
from umbod.hosting.local.runtime import configure_local_runtime
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope

from .wire import (
    CHANNEL, FEED, GROUP, INBOX, ISSUER, MODERN, VERSIONS, Replica, call as _call, discover, event_rpc,
    http_client, request, poll,
)
from tests.umbod.mcp.agent_session_support import agent_application


_EXTENSION = "io.modelcontextprotocol/events"
_CREATED = "filesystem.directory.child_created"
_FILESYSTEM = (
    "filesystem.file.content_changed", "filesystem.file.metadata_changed",
    _CREATED, "filesystem.directory.child_removed",
)


async def _poll(client: httpx2.AsyncClient, node: str, *, name: str = _CREATED, **params: Any) -> dict[str, Any]:
    arguments = params.pop("arguments", {"node_id": node})
    return await poll(client, name, arguments, **params)


@pytest.mark.asyncio
@pytest.mark.parametrize("version", VERSIONS)
async def test_public_discovery_and_static_catalogue_need_no_client_opt_in(replica: Replica, version: str) -> None:
    async with replica() as client:
        discovery = await discover(client, version)
        capabilities = discovery["capabilities"]
        assert capabilities["tools"]["listChanged"] is True
        if version == MODERN:
            assert "events" not in capabilities
            assert capabilities["extensions"][_EXTENSION] == {}
            assert discovery["supportedVersions"] == [MODERN]
            assert discovery["resultType"] == "complete"
        else:
            assert capabilities["events"] == {}
            assert discovery["protocolVersion"] == version
            assert discovery["serverInfo"]["name"] == "umbod"
        catalogue = (await event_rpc(client, "events/list"))["result"]
        assert "nextCursor" not in catalogue
        if version == MODERN:
            assert catalogue["resultType"] == "complete"
        baseline = json.loads(Path(__file__).with_name("catalogue.json").read_text())
        definitions = {event.name: event for event in (*FILESYSTEM_EVENTS, *ROUTED_EVENTS)}
        assert [event["name"] for event in catalogue["events"]] == sorted(baseline) == sorted(definitions)
        for event in catalogue["events"]:
            name = event["name"]
            definition = definitions[name]
            assert event["delivery"] == (["poll", "webhook"] if version == MODERN else ["webhook"])
            assert {key: event[key] for key in baseline[name]} == baseline[name]
            assert event["description"] == definition.description
            assert event["inputSchema"] == compress_schema(definition.arguments.model_json_schema(), prune_titles=True)
            assert event["payloadSchema"] == compress_schema(
                definition.payload.model_json_schema(mode="serialization"), prune_titles=True,
            )
            Draft202012Validator.check_schema(event["inputSchema"])
            assert event["inputSchema"]["additionalProperties"] is False
            Draft202012Validator.check_schema(event["payloadSchema"])
        page = await event_rpc(client, "events/list", cursor=CursorState(offset=2).encode())
        assert page["result"]["events"] == catalogue["events"]
        assert "nextCursor" not in page["result"]
        assert (await event_rpc(client, "events/list", cursor="invalid"))["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_original_listing_preserves_visibility_and_transport_guards(
    replica: Replica, persistence: PersistenceRuntime,
) -> None:
    await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": False})
    async with replica() as client:
        client.headers["user-agent"] = "ChatGPT/1"
        listing = rpc_result(await request(client, "events/list", {}))
        assert [event["name"] for event in listing["events"]] == [INBOX, CHANNEL, FEED]
        denied = await request(client, "events/list", {}, authorization="Bearer no-issuer")
        assert denied.json()["error"]["code"] == -32024
        mismatch = await request(client, "events/list", {}, **{"mcp-method": "tools/list"})
        assert mismatch.status_code == 400
        assert mismatch.json()["error"]["code"] == -32020
        assert (await poll(client, INBOX, {}))["result"]["events"] == []
        assert (await _poll(client, str(uuid4())))["error"]["code"] == -32024


@pytest.mark.asyncio
async def test_automatic_routing_preserves_authentication_challenge(replica: Replica) -> None:
    async with replica() as client:
        del client.headers["authorization"]
        challenge = await request(client, "events/list", {})
        automatic = await request(client, "events/list", {}, **{"user-agent": "openai-mcp/1"})
        assert automatic.status_code == challenge.status_code == 401
        assert automatic.headers["www-authenticate"] == challenge.headers["www-authenticate"]


@pytest.mark.asyncio
async def test_verified_token_without_issuer_cannot_discover_or_poll_events(replica: Replica) -> None:
    async with replica() as client:
        client.headers["authorization"] = "Bearer no-issuer"
        assert (await request(client, "events/list", {})).json()["error"]["code"] == -32024
        for name in (_CREATED, INBOX):
            assert (await poll(client, name, {}))["error"]["code"] == -32024


@pytest.mark.asyncio
async def test_header_mismatches_are_transport_errors(replica: Replica) -> None:
    async with replica() as client:
        params = {"name": _CREATED, "arguments": {"node_id": str(uuid4())}}
        for method, headers in (
            ("events/poll", {}), ("events/poll", {"mcp-name": "other"}), ("events/list", {"mcp-name": "other"}),
            ("events/list", {"mcp-method": "tools/list"}),
        ):
            response = await request(client, method, params if method == "events/poll" else {}, **headers)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == -32020


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["events/subscribe", "events/unsubscribe"])
async def test_webhook_methods_require_matching_name_header(replica: Replica, method: str) -> None:
    async with replica() as client:
        delivery = {"url": "https://receiver.invalid"}
        if method == "events/subscribe":
            delivery["secret"] = "secret"
        params = {"name": INBOX, "arguments": {}, "delivery": delivery}
        for headers in ({}, {"mcp-name": "other"}):
            response = await request(client, method, params, **headers)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == -32020
            assert "secret" not in response.text
        await discover(client, "2025-11-25")
        client.headers["mcp-name"] = "other"
        error = (await event_rpc(client, method, **params))["error"]
        assert error["code"] == -32020
        assert "secret" not in str(error)


@pytest.mark.asyncio
async def test_invalid_requests_do_not_echo_submitted_data(replica: Replica) -> None:
    async with replica() as client:
        node = str(uuid4())
        for params in (
            {"maxEvents": True}, {"maxEvents": 0}, {"maxAgeMs": -1}, {"maxAgeMs": "0"}, {"maxAgeMs": None},
            {"arguments": {}}, {"arguments": {"node_id": node, "extra": 1}}, {"arguments": {"node_id": "invalid"}},
        ):
            error = (await _poll(client, node, **params))["error"]
            assert error["code"] == -32602
            assert node not in str(error)
        assert (await request(client, "events/list", {"cursor": "opaque"})).json()["error"]["code"] == -32602
        unknown = await request(client, "events/poll", {
            "name": "unknown", "arguments": {},
        }, **{"mcp-name": "unknown"})
        assert unknown.json()["error"]["code"] == -32023
        assert "unknown" not in str(unknown.json()["error"])
        assert (await request(client, "events/stream", {})).json()["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_packaged_local_oauth_can_poll_but_raw_test_bearer_cannot(
    tmp_path: Path, persistence: PersistenceRuntime,
) -> None:
    settings = configure_local_runtime(tmp_path, 3197, 4371, False, log_level="INFO")
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(settings.mcp.permission_group_claim,))
    server = await build_test_server(settings, persistence, permissions)
    assert isinstance(server.auth, SingleTestUserOAuthProvider)
    server.auth.access_tokens["local"] = AccessToken(token="local", client_id="client", scopes=[])
    async with http_client(server, "local") as client:
        home = await _call(client, "filesystem_browse", operation="home")
        node = home["result"]["node"]["id"]
        assert (await _poll(client, node))["result"]["events"] == []
        listing = rpc_result(await request(client, "events/list", {}))
        assert [event["name"] for event in listing["events"]] == sorted(_FILESYSTEM)
        assert (await poll(client, INBOX, {}))["error"]["code"] == -32024
        client.headers["authorization"] = f"Bearer {settings.mcp.test_bearer_token}"
        assert (await request(client, "events/list", {})).json()["error"]["code"] == -32024
        assert (await poll(client, INBOX, {}))["error"]["code"] == -32024
        assert (await _poll(client, node))["error"]["code"] == -32024
        del client.headers["authorization"]
        assert (await request(client, "events/list", {})).status_code == 401
        assert (await client.post("/mcp", json=INITIALIZE)).status_code == 401


@pytest.mark.asyncio
async def test_verified_agent_cannot_enter_event_scope(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session, session.http_client() as http:
        http.headers.update({**HEADERS, "authorization": f"Bearer {session.token.get_secret_value()}"})
        assert (await request(http, "events/list", {})).json()["error"]["code"] == -32024
        assert (await _poll(http, str(uuid4())))["error"]["code"] == -32024
        assert (await poll(http, INBOX, {}))["error"]["code"] == -32024
        await discover(http, "2025-11-25")
        assert (await event_rpc(http, "events/list"))["error"]["code"] == -32024


@pytest.mark.asyncio
async def test_replacement_exposes_only_file_identity_revision_and_resource_uri(replica: Replica) -> None:
    async with replica() as client:
        home = await _call(client, "filesystem_browse", operation="home")
        created = await _call(
            client, "create_filesystem_file", parent_id=home["result"]["node"]["id"],
            name="private", metadata={"content_type": {}, "attributes": {}},
        )
        node = created["id"]
        name = "filesystem.file.content_changed"
        cursor = (await _poll(client, node, name=name))["result"]["cursor"]
        updated = await _call(
            client, "filesystem_replace_content", node_id=node, expected_revision=created["revision"],
            content={"encoding": "utf-8", "text": "sensitive"},
        )
        event, = (await _poll(client, node, name=name, cursor=cursor))["result"]["events"]
        assert event["data"] == {
            "node_id": node, "revision": updated["revision"], "uri": f"umbod://filesystem/files/{node}",
        }


@pytest.mark.asyncio
async def test_move_reports_metadata_and_removal_without_disclosing_destination(replica: Replica) -> None:
    async with replica() as client:
        home = await _call(client, "filesystem_browse", operation="home")
        root = home["result"]["node"]["id"]
        metadata = {"content_type": {}, "attributes": {}}
        file = await _call(client, "create_filesystem_file", parent_id=root, name="file", metadata=metadata)
        node = file["id"]
        folder = await _call(client, "create_filesystem_directory", parent_id=root, name="private", metadata=metadata)
        changed = "filesystem.file.metadata_changed"
        removed = "filesystem.directory.child_removed"
        file_cursor = (await _poll(client, node, name=changed))["result"]["cursor"]
        root_cursor = (await _poll(client, root, name=removed))["result"]["cursor"]
        updated = await _call(
            client, "update_filesystem_node", node_id=node, expected_revision=file["revision"], parent_id=folder["id"],
        )
        async with replica() as other:
            moved, = (await _poll(other, node, name=changed, cursor=file_cursor))["result"]["events"]
            departed, = (await _poll(other, root, name=removed, cursor=root_cursor))["result"]["events"]
        assert moved["data"] == {
            "node_id": node, "revision": updated["revision"], "uri": f"umbod://filesystem/files/{node}",
        }
        assert departed["data"] == {"node_id": root, "child_id": node}


@pytest.mark.asyncio
async def test_bootstrap_returns_a_complete_empty_page_and_rejects_bad_cursors(replica: Replica) -> None:
    async with replica() as client:
        home = await _call(client, "filesystem_browse", operation="home")
        node = home["result"]["node"]["id"]
        start = await _poll(client, node, cursor=None, maxAgeMs=1000)
        cursor = start["result"]["cursor"]
        assert {key: value for key, value in start["result"].items() if key != "_meta"} == {
            "resultType": "complete", "events": [], "cursor": cursor, "hasMore": False,
            "truncated": False, "nextPollMs": 5000,
        }
        assert (await _poll(client, node, cursor="bad"))["error"]["code"] == -32602


async def _shared_directory(persistence: PersistenceRuntime) -> str:
    management = create_filesystem_namespace_management(database=persistence.database, issuer=ISSUER)
    namespace = await management.create(CreateSharedNamespace(
        name="Shared", groups=[NamespaceGroupAccess(group_id=GROUP, access="read_write")],
    ))
    return str(namespace.root_node_id)


@pytest.mark.asyncio
async def test_poll_revalidates_mapped_membership_and_replays_on_another_replica(
    replica: Replica, persistence: PersistenceRuntime,
) -> None:
    async with replica() as client:
        await create_group_management(persistence.database).register_group(RegisterGroup(group_id=GROUP))
        mappings = create_provider_group_mappings_service(persistence.database)
        saved = await set_mappings(mappings, (ProviderGroupMapping(external_value="external", group_id=GROUP),))
        node = await _shared_directory(persistence)
        start, outsider = await asyncio.gather(
            _poll(client, node, cursor=None, maxAgeMs=1000),
            _poll(client, node, bearer="outsider"),
        )
        assert outsider["error"]["code"] == -32024
        cursor = start["result"]["cursor"]
        assert start["result"]["events"] == []
        created = await _call(client, "create_filesystem_file", parent_id=node, name="private",
                              metadata={"content_type": {}, "attributes": {}})
        async with replica() as other:
            page = (await _poll(other, node, cursor=cursor, maxEvents=1))["result"]
        event, = page["events"]
        assert set(event) == {"eventId", "name", "timestamp", "data"}
        assert event["name"] == _CREATED
        assert event["data"] == {"node_id": node, "child_id": created["id"]}
        catalogue = rpc_result(await request(client, "events/list", {}))
        schema = next(item["payloadSchema"] for item in catalogue["events"] if item["name"] == _CREATED)
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(event["data"])
        assert (await _poll(client, node, cursor=cursor))["result"]["events"] == [event]
        await reset_mappings(persistence.database, saved)
        assert (await _poll(client, node, cursor=cursor))["error"]["code"] == -32024
        client.headers["user-agent"] = "openai-mcp/1"
        assert (await _poll(client, node, cursor=cursor))["error"]["code"] == -32024


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", [False, True])
async def test_messaging_does_not_depend_on_filesystem_visibility(
    replica: Replica, persistence: PersistenceRuntime, unavailable: bool,
) -> None:
    async with replica() as client:
        if unavailable:
            await save_raw_settings(persistence.database, {"mcp_filesystem_enabled": "true"})
        else:
            settings = create_system_settings_service(persistence.database)
            await settings.set_mcp_filesystem_enabled("administrator", UpdateMcpFilesystemSettings(mcp_filesystem_enabled=False))
        catalogue = rpc_result(await request(client, "events/list", {}))
        assert [event["name"] for event in catalogue["events"]] == sorted([INBOX, CHANNEL, FEED])
        assert (await poll(client, INBOX, {}))["result"]["events"] == []
        assert (await _poll(client, str(uuid4())))["error"]["code"] == -32024


@pytest.mark.asyncio
async def test_connector_scope_blocks_both_providers(replica: Replica) -> None:
    async with replica() as client:
        client.headers["user-agent"] = "ChatGPT/1"
        token = set_request_connector_scope("connector")
        try:
            assert "events" not in (await discover(client, MODERN))["capabilities"]
            assert (await request(client, "events/list", {})).json()["error"]["code"] == -32024
            assert (await poll(client, INBOX, {}))["error"]["code"] == -32024
            assert (await _poll(client, str(uuid4())))["error"]["code"] == -32024
            assert "events" not in (await discover(client, "2025-11-25"))["capabilities"]
            assert (await event_rpc(client, "events/list"))["error"]["code"] == -32024
        finally:
            reset_request_connector_scope(token)


@pytest.mark.asyncio
async def test_messaging_arguments_are_closed_and_never_echoed(replica: Replica) -> None:
    async with replica() as client:
        for name, arguments in (
            (INBOX, {"secret": "secret"}), (CHANNEL, {}), (CHANNEL, {"channel_id": " "}),
            (CHANNEL, {"channel_id": "secret", "groups": []}), (FEED, {"publisher_id": "secret" * 40}),
            (FEED, {"publisher_id": 1}), (FEED, {"issuer": "secret"}), (FEED, {}),
        ):
            error = (await poll(client, name, arguments))["error"]
            assert error["code"] == -32602
            assert "secret" not in str(error)
        response = await request(client, "events/poll", {"name": INBOX, "arguments": []}, **{"mcp-name": INBOX})
        assert response.json()["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_native_inbox_poll_accepts_omitted_arguments(replica: Replica) -> None:
    async with replica() as client:
        for arguments in ({}, {"arguments": None}):
            response = await request(client, "events/poll", {"name": INBOX, **arguments}, **{"mcp-name": INBOX})
            assert rpc_result(response)["events"] == []


@pytest.mark.asyncio
async def test_concurrent_inboxes_and_directory_keep_independent_positions(replica: Replica) -> None:
    async with replica() as client:
        home = await _call(client, "filesystem_browse", operation="home")
        node = home["result"]["node"]["id"]
        directory, member, outsider = await asyncio.gather(
            _poll(client, node), poll(client, INBOX, {}), poll(client, INBOX, {}, bearer="outsider"),
        )
        cursor = directory["result"]["cursor"]
        for name in ("first", "second"):
            created = await _call(client, "create_filesystem_file", parent_id=node, name=name,
                                  metadata={"content_type": {}, "attributes": {}})
            page, resumed, rebound = await asyncio.gather(
                _poll(client, node, cursor=cursor, maxEvents=1),
                poll(client, INBOX, {}, bearer="outsider", cursor=outsider["result"]["cursor"]),
                poll(client, INBOX, {}, bearer="outsider", cursor=member["result"]["cursor"]),
            )
            event, = page["result"]["events"]
            assert event["data"] == {"node_id": node, "child_id": created["id"]}
            cursor = page["result"]["cursor"]
            assert resumed["result"]["events"] == []
            assert rebound["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_filesystem_and_inbox_cursors_cannot_be_exchanged(replica: Replica) -> None:
    async with replica() as client:
        home = await _call(client, "filesystem_browse", operation="home")
        node = home["result"]["node"]["id"]
        inbox = (await poll(client, INBOX, {}))["result"]["cursor"]
        directory = (await _poll(client, node))["result"]["cursor"]
        assert (await poll(client, INBOX, {}, cursor=directory))["error"]["code"] == -32602
        assert (await _poll(client, node, cursor=inbox))["error"]["code"] == -32602
