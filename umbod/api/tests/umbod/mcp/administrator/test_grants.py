from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator
from mcp.types import Tool

from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, GroupConnectorPermissionRecord
from umbod.core.persistence import Database, InsertCommand, TransactionMode
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import submit_connector, update_connector
from .test_application import descriptor_snapshot as descriptor_snapshot
from .test_application import descriptors as descriptors
from .test_publication import DOWNSTREAM, configure_downstream, inspect, publication
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)


GROUP = " Team "
CONNECTOR = {"kind": "connector", "connector_id": "reports"}
CAPABILITY = {"kind": "connector_capability", "connector_id": "reports", "capability_kind": "prompt", "capability_key": "summary"}
READ = {"request": {"operation": "read_group_grants", "group_id": GROUP}}


@pytest.fixture
def verified_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    def verified_caller(server: object) -> CallerContext:
        return CallerContext(
            authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://issuer.example.test"), subject="caller"),
        )

    monkeypatch.setattr("umbod.mcp.administrator.principal.get_caller_context", verified_caller)


async def _register(database: Database) -> None:
    await register_skill_group(database, GROUP)


def _connector_change(instance_id: str, connector_id: str, status: str) -> dict[str, Any]:
    return _write(instance_id, operation="patch_connectors", connectors=[
        {"connector_id": connector_id, "permission_status": status},
    ])


def _write(instance_id: str, **patch: object) -> dict[str, Any]:
    return {"request": {"operation": "patch_group_grant", "group_id": GROUP, "instance_id": instance_id, "patch": patch}}


async def _snapshot(client: Client[Any]) -> dict[str, Any]:
    response = await client.call_tool("admin_inspect", READ)
    assert response.structured_content is not None
    return response.structured_content["result"]["result"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_empty_selection_returns_identity_for_exact_skill_grant_and_revoke(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    resource = {"kind": "skill", "name": "review"}

    async def provision(database: Database) -> None:
        await _register(database)
        source = await configure_skill_source(database)
        await publish_skills(DatabaseSkillSnapshotStore(database, registry=DEFAULT_TARGET_REGISTRY), source, "private skill instructions", "review")
        resource["source_id"] = str(source.id)

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        selected = await client.call_tool("admin_inspect", {"request": {**READ["request"], "resource_kind": "skill"}})
        selected_grants = selected.structured_content["result"]["result"]
        identity = selected_grants["instance_id"]
        assert selected_grants == {
            "group_id": GROUP, "instance_id": identity, "resource_kind": "skill", "grants": [],
        }
        assignment = {"resource": resource, "action": "use"}
        granted = await client.call_tool("admin_apply", _write(identity, operation="grant", **assignment))
        assert granted.structured_content == {"result": {"operation": "patch_group_grant", "result": {"group_id": GROUP, "status": "applied"}}}
        assert await _snapshot(client) == {**selected_grants, "resource_kind": "all", "grants": [assignment]}
        await client.call_tool("admin_apply", _write(identity, operation="revoke", **assignment))
        assert (await _snapshot(client))["grants"] == []


@pytest.mark.asyncio
async def test_stale_managed_grant_can_only_be_revoked(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    connector_id = f"sdk:{uuid4()}"
    resource = {"kind": "connector", "connector_id": connector_id}

    async def provision(database: Database) -> None:
        await _register(database)
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(row=GroupConnectorPermissionRecord(
                group_id=GROUP, connector_id=connector_id,
            )))

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        before = await _snapshot(client)
        identity = before["instance_id"]
        assert before["grants"] == [{"resource": resource, "action": "access"}]
        await client.call_tool("admin_apply", _connector_change(identity, connector_id, "disabled"))
        assert (await _snapshot(client))["grants"] == []
        grant = _connector_change(identity, connector_id, "enabled")
        rejected = await client.call_tool("admin_apply", grant, raise_on_error=False)
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "unsupported_resource_kind"
        assert (await _snapshot(client))["grants"] == []


@pytest.mark.asyncio
async def test_missing_group_has_no_identity_and_patch_does_not_register_it(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        patch = _connector_change(uuid4().hex, "reports", "disabled")
        rejected = await client.call_tool("admin_apply", patch, raise_on_error=False)
        missing = await client.call_tool("admin_inspect", READ, raise_on_error=False)
    assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_instance_changed"
    assert missing.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_not_found"
    assert missing.structured_content is None


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_stale_registration_cannot_grant_a_skill(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_register) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        skill = {"kind": "skill", "name": "review", "source_id": str(uuid4())}
        patch = _write(uuid4().hex, operation="grant", resource=skill, action="use")
        rejected = await client.call_tool("admin_apply", patch, raise_on_error=False)
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_instance_changed"
        assert (await _snapshot(client))["grants"] == []


@asynccontextmanager
async def _connector_client(telemetry: McpTelemetryDependencies) -> AsyncGenerator[tuple[Client[Any], str]]:
    settings = application_settings()
    upload_id: str

    async def provision(database: Database) -> None:
        nonlocal upload_id
        await _register(database)
        await configure_downstream(database)
        upload_id = (await submit_connector(database, direct_only=True))["connector_id"]

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        await client.call_tool("admin_apply", publication(DOWNSTREAM, "published"))
        yield client, upload_id


@pytest.mark.asyncio
@pytest.mark.parametrize("direct_only, revision, failure", [(True, 0, "direct_tools_required"), (False, 1, "tool_exposure_revision_conflict")])
async def test_exposure_failure_rolls_back_batch_grants(
    telemetry: McpTelemetryDependencies, direct_only: bool, revision: int, failure: str,
) -> None:
    async with _connector_client(telemetry) as (client, upload_id):
        before = await _snapshot(client)
        patch = _write(
            before["instance_id"], operation="patch_connectors",
            connectors=[{"connector_id": "reports", "permission_status": "enabled"}],
            exposures=[{"connector_id": upload_id if direct_only else "reports", "mode": "deferred", "expected_revision": revision}],
        )
        rejected = await client.call_tool("admin_apply", patch, raise_on_error=False)
        assert rejected.is_error and rejected.meta is not None
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == failure
        assert await _snapshot(client) == before


@pytest.mark.asyncio
async def test_mixed_managed_wildcard_rejects_entire_batch(telemetry: McpTelemetryDependencies) -> None:
    async with _connector_client(telemetry) as (client, upload_id):
        before = await _snapshot(client)
        changes = [{"connector_id": key, "permission_status": "enabled"} for key in ("reports", upload_id)]
        batch = _write(before["instance_id"], operation="patch_connectors", connectors=changes)
        rejected = await client.call_tool("admin_apply", batch, raise_on_error=False)
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "unsupported_resource_kind"
        assert await _snapshot(client) == before


@pytest.mark.asyncio
async def test_connector_batch_applies_grants_and_exposure_then_exact_revokes_preserve_other_targets(
    telemetry: McpTelemetryDependencies,
) -> None:
    async with _connector_client(telemetry) as (client, _):
        activate = update_connector([{
            "operation": "set_capability_activation", "capability_kind": "prompt", "capability_key": "summary", "activation_status": "enabled",
        }])
        await client.call_tool("admin_apply", {"request": {**activate, "connector": DOWNSTREAM}})
        identity = (await _snapshot(client))["instance_id"]
        patch = _write(
            identity, operation="patch_connectors",
            connectors=[{"connector_id": "reports", "permission_status": "enabled"}],
            capabilities=[{"connector_id": "reports", "capability_kind": "prompt", "capability_key": "summary", "permission_status": "enabled"}],
            exposures=[{"connector_id": "reports", "mode": "deferred", "expected_revision": 0}],
        )
        await client.call_tool("admin_apply", patch)
        assert (await inspect(client, DOWNSTREAM))["exposure"]["policy"]["groups"] == {GROUP: {"mode": "deferred"}}
        connector = {"resource": CONNECTOR, "action": "access"}
        capability = {"resource": CAPABILITY, "action": "use"}
        assert (await _snapshot(client))["grants"] == [connector, capability]
        await client.call_tool("admin_apply", _write(identity, operation="patch_connectors", capabilities=[{
            "connector_id": "reports", "capability_kind": "prompt", "capability_key": "summary", "permission_status": "disabled",
        }]))
        assert (await _snapshot(client))["grants"] == [connector]
        await client.call_tool("admin_apply", _connector_change(identity, "reports", "disabled"))
        assert (await _snapshot(client))["grants"] == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("verified_identity")
async def test_namespace_patch_checks_revision_and_preserves_other_groups(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    settings = settings.model_copy(update={"oidc": settings.oidc.model_copy(update={"issuer_url": "https://issuer.example.test"})})

    async def provision(database: Database) -> None:
        await _register(database)
        await register_skill_group(database, "other")

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        other = {"group_id": "other", "access": "read"}
        inspected = await client.call_tool("admin_inspect", {"request": {"operation": "read_group_grants", "group_id": "other"}})
        change = {**other, "instance_id": inspected.structured_content["result"]["result"]["instance_id"]}
        created = await client.call_tool("admin_apply", {"request": {
            "operation": "create_namespace", "namespace": {"name": "Shared", "access_changes": [change]},
        }})
        namespace = created.structured_content["result"]["result"]
        updated = await client.call_tool("admin_apply", {"request": {
            "operation": "update_namespace", "namespace_id": namespace["id"],
            "namespace": {
                "name": "Renamed", "description": "Notes", "expected_revision": namespace["revision"],
                "expected_root_revision": namespace["root_revision"], "access_changes": [{**change, "access": "read_write"}],
            },
        }})
        namespace = updated.structured_content["result"]["result"]
        assert (namespace["revision"], namespace["root_revision"], namespace["description"]) == (2, 2, "Notes")
        patch = _write(
            (await _snapshot(client))["instance_id"], operation="set_namespace_access", access="read_write",
            resource={"kind": "filesystem_namespace", "namespace_id": namespace["id"]}, expected_revision=namespace["revision"],
        )
        await client.call_tool("admin_apply", patch)
        patch["request"]["patch"]["access"] = "none"
        rejected = await client.call_tool("admin_apply", patch, raise_on_error=False)
        assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "filesystem_policy_stale"
        listed = await client.call_tool("admin_discover", {"request": {"operation": "list_namespaces"}})
        current = listed.structured_content["result"]["result"][0]
        assert {**other, "access": "read_write"} in current["groups"]
        assert {"group_id": GROUP, "access": "read_write"} in current["groups"]
        patch["request"]["patch"]["expected_revision"] = current["revision"]
        await client.call_tool("admin_apply", patch)
        assert (await _snapshot(client))["grants"] == []


@pytest.mark.asyncio
async def test_local_test_administrator_cannot_change_skill_or_namespace_access(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_register) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        before = await _snapshot(client)
        change = {"group_id": GROUP, "instance_id": before["instance_id"], "access": "none"}
        for patch in (
            {"request": {"operation": "create_namespace", "namespace": {"name": "New", "access_changes": [change]}}},
            {"request": {"operation": "update_namespace", "namespace_id": str(uuid4()),
                         "namespace": {"name": "New", "expected_revision": 1, "access_changes": [change]}}},
            _write(before["instance_id"], operation="grant", action="use",
                   resource={"kind": "skill", "source_id": str(uuid4()), "name": "review"}),
            _write(before["instance_id"], operation="set_namespace_access", access="read", expected_revision=1,
                   resource={"kind": "filesystem_namespace", "namespace_id": str(uuid4())}),
        ):
            denied = await client.call_tool("admin_apply", patch, raise_on_error=False)
            assert denied.is_error and denied.meta is not None
            assert denied.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "verified_administrator_required"
        assert await _snapshot(client) == before


@pytest.mark.asyncio
async def test_unprivileged_calls_cannot_read_or_patch_grants(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings(administrator=False)
    async with application(settings, telemetry, provision=_register) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        patch = _connector_change(uuid4().hex, "reports", "disabled")
        for tool, arguments in (("admin_inspect", READ), ("admin_apply", patch)):
            denied = await client.call_tool(tool, arguments, raise_on_error=False)
            assert denied.is_error and denied.structured_content is None
            assert "group_instance_changed" not in str(denied.content)


@pytest.mark.asyncio
async def test_retired_operations_and_singletons_are_not_discovered_or_accepted(telemetry: McpTelemetryDependencies) -> None:
    settings = application_settings()
    async with application(settings, telemetry, provision=_register) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        tools = {item.name: item for item in await client.list_tools()}
        before = await _snapshot(client)
        for tool, arguments in (
            ("admin_inspect", {"request": {"operation": "read_group_permissions", "group_id": GROUP}}),
            ("admin_apply", {"request": {
                "operation": "update_group_permissions", "group_id": GROUP,
                "connectors": [{"connector_id": "reports", "permission_status": "disabled"}],
            }}),
            ("admin_apply", {"request": {
                "operation": "update_internal_tool_exposure", "provider": "filesystem", "expected_revision": 0,
                "policy": {"mode": "direct", "groups": {GROUP: {"mode": "deferred"}}},
            }}),
            ("admin_apply", _write(before["instance_id"], operation="revoke", resource=CONNECTOR, action="access")),
            ("admin_apply", _write(before["instance_id"], operation="grant", resource=CAPABILITY, action="use")),
        ):
            descriptor = tools[tool]
            assert not Draft202012Validator(descriptor.input_schema).is_valid(arguments)
            operation = arguments["request"]["operation"]
            if operation != "patch_group_grant":
                assert operation not in repr(descriptor)
            rejected = await client.call_tool(tool, arguments, raise_on_error=False)
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "invalid_arguments"
        assert await _snapshot(client) == before


def test_patch_schema_rejects_mismatched_actions_node_writes_and_empty_batches(descriptors: dict[str, Tool]) -> None:
    validator = Draft202012Validator(descriptors["admin_apply"].input_schema)
    for patch in (
        {"operation": "grant", "resource": CONNECTOR, "action": "access"},
        {"operation": "revoke", "resource": CAPABILITY, "action": "use"},
        {"operation": "grant", "resource": CONNECTOR, "action": "use"},
        {"operation": "revoke", "resource": CAPABILITY, "action": "access"},
        {"operation": "grant", "resource": {"kind": "filesystem_node", "node_id": str(uuid4())}, "action": "read"},
        {"operation": "patch_connectors", "connectors": []},
        {"operation": "patch_connectors", "exposures": [{"connector_id": "test", "mode": "inherit", "expected_revision": "0"}]},
    ):
        assert not validator.is_valid(_write(uuid4().hex, **patch))
