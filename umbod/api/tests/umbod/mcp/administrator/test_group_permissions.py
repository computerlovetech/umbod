from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4
import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator, FormatChecker
from mcp.types import Tool

from tests.support.connector_permissions import permission_grants
from tests.support.skill_grant_persistence import publish_skills, register_skill_group
from tests.support.skill_snapshot_persistence import configure_skill_source
from umbod.core.filesystem.models import AccessGrant, Ownership, Permission, Principal, PrincipalType
from umbod.core.filesystem.namespaces import CreateSharedNamespace, NamespaceGroupAccess, SharedNamespaceView
from umbod.core.filesystem.stores.access_control import DatabaseAccessControl
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.permissions.stores.schema import CONNECTOR_PERMISSION_TABLE, GroupConnectorPermissionRecord
from umbod.core.persistence import Database, InsertCommand, PersistenceOperationError, TransactionMode
from umbod.core.skills.grant_store import DatabaseSkillGrantService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.support.fastmcp_applications import CheckedToolSchemas

from .test_application import descriptor_snapshot as descriptor_snapshot
from .test_application import descriptors as descriptors
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)

GROUP_ID = " Téam "
OPERATION = "read_group_permissions"
RESOURCE_KINDS = ("connector", "connector_capability", "skill", "filesystem_node", "filesystem_namespace")
SELECTORS = ("all", *RESOURCE_KINDS)
ISSUER = "https://issuer.example.test"
OTHER_ISSUER = "https://another.example.test"
NODE_ID = UUID("bc1d376b-e5db-4f34-9b76-689f1eef1fe4")


def _arguments(group_id: str, **fields: object) -> dict[str, Any]:
    return {"request": {"operation": OPERATION, "group_id": group_id, **fields}}


def _response(group_id: str, **fields: object) -> dict[str, Any]:
    return {"result": {"operation": OPERATION, "result": {"group_id": group_id, **fields}}}


def _grant(kind: str, action: str, **identity: str) -> dict[str, Any]:
    return {"resource": {"kind": kind, **identity}, "action": action}


async def _inspect_output_schema(client: Client[Any], tool_schemas: CheckedToolSchemas) -> Draft202012Validator:
    descriptor = next(tool for tool in await client.list_tools() if tool.name == "admin_inspect")
    assert descriptor.output_schema is not None
    tool_schemas.check(descriptor.output_schema, Draft202012Validator)
    return Draft202012Validator(descriptor.output_schema, format_checker=FormatChecker())


async def _seed_connector_and_skill_assignments(database: Database) -> UUID:
    group = await register_skill_group(database, GROUP_ID)
    other = await register_skill_group(database, GROUP_ID.strip())
    connector_permissions = await create_group_permission_store(database)
    await connector_permissions.update_group_permissions(permission_grants(
        group_id=group.group_id,
        connector_ids=("stale-connector",),
        capabilities=(ConnectorCapabilityRef(
            connector_id="stale-connector", capability_kind="resource_template", capability_key="details",
        ),),
    ))
    await connector_permissions.update_group_permissions(permission_grants(
        group_id=other.group_id, connector_ids=("other-connector",), capabilities=(),
    ))
    source = await configure_skill_source(database)
    await publish_skills(DatabaseSkillSnapshotStore(database), source, "private skill instructions", "review")
    assert await DatabaseSkillGrantService(database).grant(group, SkillRef(source_id=source.id, name="review"))
    return source.id


async def _seed_filesystem_assignments(database: Database) -> SharedNamespaceView:
    group = Principal(type=PrincipalType.GROUP, issuer=ISSUER, id=GROUP_ID)
    access = DatabaseAccessControl(database)
    await access.add_grant(AccessGrant(
        node_id=NODE_ID, principal=group, permissions={Permission.SHARE, Permission.READ}, recursive=True,
    ))
    await access.add_grant(AccessGrant(
        node_id=NODE_ID, principal=Principal(type=PrincipalType.GROUP, issuer=OTHER_ISSUER, id=GROUP_ID),
        permissions={Permission.DISCOVER}, recursive=False,
    ))
    await access.add_grant(AccessGrant(
        node_id=NODE_ID, principal=Principal(type=PrincipalType.USER, issuer=ISSUER, id=GROUP_ID),
        permissions={Permission.WRITE}, recursive=True,
    ))
    await access.set_owner(Ownership(node_id=uuid4(), owner=group))
    namespace = await DatabaseNamespaceRegistry(database).create(CreateSharedNamespace(
        name="Shared", description="Private namespace description",
        groups=[NamespaceGroupAccess(group_id=GROUP_ID, access="read")],
    ), ISSUER)
    assert isinstance(namespace, SharedNamespaceView)
    return namespace


@asynccontextmanager
async def _assigned_group(
    telemetry: McpTelemetryDependencies,
) -> AsyncIterator[tuple[Client[Any], list[dict[str, Any]]]]:
    expected: list[dict[str, Any]] = []

    async def provision(database: Database) -> None:
        source_id = await _seed_connector_and_skill_assignments(database)
        namespace = await _seed_filesystem_assignments(database)
        expected.extend([
            _grant("connector", "access", connector_id="stale-connector"),
            _grant("connector_capability", "use", connector_id="stale-connector",
                   capability_kind="resource_template", capability_key="details"),
            _grant("skill", "use", source_id=str(source_id), name="review"),
            _grant("filesystem_node", "discover", node_id=str(NODE_ID), issuer=OTHER_ISSUER, scope="node_only"),
            *(_grant("filesystem_node", action, node_id=str(NODE_ID), issuer=ISSUER, scope="recursive")
              for action in ("read", "share")),
            *(_grant("filesystem_namespace", action, namespace_id=str(namespace.id),
                     root_node_id=str(namespace.root_node_id), issuer=ISSUER, scope="recursive")
              for action in ("discover", "read")),
        ])

    settings = application_settings()
    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        yield client, expected


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", SELECTORS)
async def test_read_group_permissions_returns_only_stored_assignments_of_selected_kinds(
    telemetry: McpTelemetryDependencies, selector: str,
    tool_schemas: CheckedToolSchemas,
) -> None:
    async with _assigned_group(telemetry) as (client, assignments):
        output = await _inspect_output_schema(client, tool_schemas)
        result = await client.call_tool("admin_inspect", _arguments(GROUP_ID, resource_kind=selector))

    assert result.structured_content == _response(
        GROUP_ID, resource_kind=selector,
        grants=[grant for grant in assignments if selector in ("all", grant["resource"]["kind"])],
    )
    output.validate(result.structured_content)


@pytest.mark.asyncio
async def test_read_group_permissions_omission_keeps_connector_only_wire_shape(
    telemetry: McpTelemetryDependencies,
    tool_schemas: CheckedToolSchemas,
) -> None:
    async with _assigned_group(telemetry) as (client, _):
        output = await _inspect_output_schema(client, tool_schemas)
        result = await client.call_tool("admin_inspect", _arguments(GROUP_ID))

    assert result.structured_content == _response(
        GROUP_ID, connector_ids=["stale-connector"], capabilities=[{
            "connector_id": "stale-connector", "capability_kind": "resource_template", "capability_key": "details",
        }],
    )
    output.validate(result.structured_content)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "group_id, selector, expected",
    [
        (GROUP_ID.strip(), "skill", {"grants": []}),
        (GROUP_ID.strip(), "all", {"grants": [_grant("connector", "access", connector_id="other-connector")]}),
        (GROUP_ID.lower(), "all", {"grants": []}),
        ("unknown", None, {"connector_ids": [], "capabilities": []}),
    ],
)
async def test_read_group_permissions_preserves_exact_id_and_returns_empty_when_no_grants_match(
    telemetry: McpTelemetryDependencies, group_id: str, selector: str | None, expected: dict[str, Any],
    tool_schemas: CheckedToolSchemas,
) -> None:
    selection = {} if selector is None else {"resource_kind": selector}
    async with _assigned_group(telemetry) as (client, _):
        output = await _inspect_output_schema(client, tool_schemas)
        result = await client.call_tool("admin_inspect", _arguments(group_id, **selection))

    assert result.structured_content == _response(group_id, **selection, **expected)
    output.validate(result.structured_content)


@pytest.mark.asyncio
async def test_read_group_permissions_discovery_accepts_only_omission_or_public_selectors(
    telemetry: McpTelemetryDependencies,
    tool_schemas: CheckedToolSchemas,
) -> None:
    settings = application_settings()
    async with application(settings, telemetry) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        descriptor = next(tool for tool in await client.list_tools() if tool.name == "admin_inspect")
        tool_schemas.check(descriptor.input_schema, Draft202012Validator)
        validator = Draft202012Validator(descriptor.input_schema)
        validator.validate(_arguments(""))
        for selector in SELECTORS:
            validator.validate(_arguments(GROUP_ID, resource_kind=selector))
        assert "not effective access" in descriptor.description
        for selector in (None, "legacy", "unknown", "", "All", 1):
            arguments = _arguments(GROUP_ID, resource_kind=selector)
            assert not validator.is_valid(arguments)
            result = await client.call_tool("admin_inspect", arguments, raise_on_error=False)
            assert result.is_error
            assert result.structured_content is None


@pytest.mark.asyncio
async def test_read_group_permissions_reports_failure_without_partial_assignments(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable_namespace_reader(group_read: object) -> object:
        raise PersistenceOperationError("Private storage failure")

    monkeypatch.setattr(
        "umbod.core.administrator.grants.group_grants.bound_filesystem_namespace_grant_reader",
        unavailable_namespace_reader,
    )
    async with _assigned_group(telemetry) as (client, assignments):
        assert any(grant["resource"]["kind"] == "connector" for grant in assignments)
        result = await client.call_tool(
            "admin_inspect", _arguments(GROUP_ID, resource_kind="all"), raise_on_error=False,
        )

    assert result.is_error
    assert result.structured_content is None
    assert "Private storage failure" not in str(result.content)


def test_read_group_permissions_output_schema_pairs_resource_identity_with_stored_actions(
    descriptors: dict[str, Tool],
) -> None:
    schema = descriptors["admin_inspect"].output_schema
    assert schema is not None
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    for invalid in (
        _grant("connector", "use", connector_id="stale-connector"),
        _grant("connector", "access"),
        _grant("skill", "use", source_id="not-a-uuid", name="review"),
        _grant("all", "access", connector_id="stale-connector"),
    ):
        assert not validator.is_valid(_response(GROUP_ID, resource_kind="all", grants=[invalid]))


async def _seed_pre_catalogue_connector_assignments(database: Database) -> None:
    await database.ensure_schema((CONNECTOR_PERMISSION_TABLE,))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        for connector_id in ("stale-z", "stale-a"):
            await session.insert(CONNECTOR_PERMISSION_TABLE, InsertCommand(
                row=GroupConnectorPermissionRecord(group_id="", connector_id=connector_id),
            ))


@pytest.mark.asyncio
async def test_read_group_permissions_startup_recovers_stale_legacy_connector_assignments(
    telemetry: McpTelemetryDependencies,
    tool_schemas: CheckedToolSchemas,
) -> None:
    settings = application_settings()
    async with (
        application(settings, telemetry, provision_before_readiness=_seed_pre_catalogue_connector_assignments) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        output = await _inspect_output_schema(client, tool_schemas)
        legacy = await client.call_tool("admin_inspect", _arguments(""))
        selected = await client.call_tool("admin_inspect", _arguments("", resource_kind="all"))

    assert legacy.structured_content == _response("", connector_ids=["stale-a", "stale-z"], capabilities=[])
    assert selected.structured_content == _response("", resource_kind="all", grants=[
        _grant("connector", "access", connector_id="stale-a"),
        _grant("connector", "access", connector_id="stale-z"),
    ])
    output.validate(legacy.structured_content)
    output.validate(selected.structured_content)
