import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator
from mcp.types import Tool
from pydantic import TypeAdapter, ValidationError

from tests.support.explicit_group_grants import register_group_instance
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.identity_directory import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory
from umbod.core.persistence import Database
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.core.system_settings.provider_group_mappings import (
    ProviderGroupMappingsService,
    create_provider_group_mappings_service,
)
from umbod.mcp.administrator.operations import APPLY
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import descriptor_snapshot as descriptor_snapshot
from .test_application import descriptors as descriptors
from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    transport,
    telemetry as telemetry,
)
from tests.umbod.mcp.administrator.review_support import unexpected_prompt


SEARCH = "search_observed_groups"
READ = "read_provider_group_mappings"
UPDATE = "update_provider_group_mappings"
PAIR = {"external_value": ' Team "A"\n', "group_id": " ops "}
OTHER = {"external_value": "team", "group_id": " ops "}
SHARED = {"external_value": PAIR["external_value"], "group_id": "admin"}
ISSUER = "https://issuer.example.test"
CLAIM = "provider_roles"
REVISION = "a" * 64
CONFLICT = "provider_group_mappings_revision_conflict"


def update(revision: str, operation: str, **fields: object) -> dict[str, Any]:
    command = {"operation": operation, "expected_revision": revision, **fields}
    return {"operation": UPDATE, "reset" if operation == "reset" else "change": command}


async def snapshot(client: Client[Any]) -> dict[str, Any]:
    response = await client.call_tool("admin_inspect", {"request": {"operation": READ}})
    return response.structured_content["result"]["result"]


async def apply(client: Client[Any], request: dict[str, Any]) -> dict[str, Any]:
    response = await client.call_tool("admin_apply", {"request": request})
    return response.structured_content["result"]["result"]


async def register(database: Database) -> None:
    await register_group_instance(database, PAIR["group_id"])
    await register_group_instance(database, SHARED["group_id"])


@asynccontextmanager
async def client_with_groups(telemetry: McpTelemetryDependencies) -> AsyncIterator[Client[Any]]:
    settings = application_settings()
    async with (
        application(settings, telemetry, provision=register) as app,
        Client(transport(app, settings.mcp.test_bearer_token), elicitation_handler=unexpected_prompt) as client,
    ):
        yield client


async def _observe(database: Database) -> None:
    directory = DatabaseIdentityDirectory(database)
    for issuer, claim, groups in (
        (ISSUER, CLAIM, ("TEAM B", " Team A ", "unrelated")),
        (ISSUER, "groups", (" Team 0",)),
        ("https://other.example.test", CLAIM, (" Team 1",)),
    ):
        await directory.observe(IdentityObservation(
            issuer=issuer, subject="private", claim=claim, groups=groups,
            name="Private", email="", email_verification="unknown",
            observed_at=datetime(2026, 1, 2, tzinfo=UTC),
        ))


@pytest.mark.asyncio
@pytest.mark.parametrize("issuer", [ISSUER, ""])
async def test_search_only_returns_matching_groups_from_the_configured_scope(
    telemetry: McpTelemetryDependencies, issuer: str, descriptors: dict[str, Tool],
) -> None:
    settings = application_settings()
    settings = settings.model_copy(update={
        "oidc": settings.oidc.model_copy(update={"issuer_url": issuer}),
        "mcp": settings.mcp.model_copy(update={"permission_group_claim": CLAIM}),
    })
    async with (
        application(settings, telemetry, provision=_observe) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        response = await client.call_tool("admin_discover", {
            "request": {"operation": SEARCH, "query": "eAm", "limit": 1},
        })
    Draft202012Validator(descriptors["admin_discover"].output_schema).validate(response.structured_content)
    seen = "2026-01-02T00:00:00Z"
    assert response.structured_content == {"result": {"operation": SEARCH, "result": {
        "issuer": issuer, "claim": CLAIM, "has_more": bool(issuer),
        "groups": [{"value": " Team A ", "first_seen_at": seen, "last_seen_at": seen}] if issuer else [],
    }}}


@pytest.mark.asyncio
async def test_invalid_scope_and_untrusted_fields_are_rejected_in_discovery_and_at_runtime(
    telemetry: McpTelemetryDependencies, descriptors: dict[str, Tool],
) -> None:
    async with client_with_groups(telemetry) as mapping_client:
        validator = Draft202012Validator(descriptors["admin_discover"].input_schema)
        for fields in ({"issuer": ISSUER}, {"claim": CLAIM}, {"limit": 0}, {"limit": 101},
                       {"query": "a" * 1001}, {"role": "administrator"}):
            arguments = {"request": {"operation": SEARCH, **fields}}
            assert not validator.is_valid(arguments)
            result = await mapping_client.call_tool("admin_discover", arguments, raise_on_error=False)
            assert result.is_error and result.structured_content is None


def test_discovery_explains_observation_limits_exact_values_and_recovery(descriptors: dict[str, Tool]) -> None:
    discover = descriptors["admin_discover"].description
    assert SEARCH in discover and "list_groups" in discover and "not required" in discover
    inspect = descriptors["admin_inspect"].description
    assert READ in inspect and "built_in_default" in inspect and "admin_override" in inspect
    apply_description = descriptors["admin_apply"].description
    for term in (UPDATE, READ, "replace", "expected_revision", "whitespace", "confirmation"):
        assert term in apply_description


def test_mapping_schema_rejects_mixed_branches_missing_guards_and_forged_approval(
    descriptors: dict[str, Tool],
) -> None:
    validator = Draft202012Validator(descriptors["admin_apply"].input_schema)
    change = update(REVISION, "set", mappings=[])
    reset = update(REVISION, "reset")
    for request in (
        {"operation": UPDATE}, {**change, **reset}, {**reset, "approved": True},
        {"operation": UPDATE, "change": reset["reset"]},
        {"operation": UPDATE, "reset": change["change"]},
        {"operation": UPDATE, "change": {"operation": "set", "mappings": []}},
        update(REVISION, "reset", approved=True), update("A" * 64, "reset"),
        update("bad", "edit", add=[PAIR]), update(REVISION, "set", mappings=[{"group_id": "x"}]),
    ):
        assert not validator.is_valid({"request": request})
        with pytest.raises(ValidationError):
            TypeAdapter(APPLY.request_type).validate_python(request)


@pytest.mark.asyncio
async def test_mapping_results_match_published_schemas_and_preserve_explicit_empty_override(
    telemetry: McpTelemetryDependencies, descriptors: dict[str, Tool],
) -> None:
    settings = application_settings()
    service: ProviderGroupMappingsService

    async def provision(database: Database) -> None:
        nonlocal service
        service = create_provider_group_mappings_service(database)

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as mapping_client,
    ):
        original = (await service.get("administrator")).model_dump(mode="json")
        assert original == await snapshot(mapping_client)
        assert original["source"] == "built_in_default" and original["mappings"] == []
        request = update(original["revision"], "set", mappings=[])
        saved = await apply(mapping_client, request)
        assert saved == {"source": "admin_override", "mappings": [], "revision": saved["revision"]}
        assert original["revision"] != saved["revision"]
        assert saved == await snapshot(mapping_client)
        assert saved == (await service.get("administrator")).model_dump(mode="json")
        assert saved == await apply(mapping_client, update(saved["revision"], "set", mappings=[]))
        for tool, operation in (("admin_inspect", READ), ("admin_apply", UPDATE)):
            validator = Draft202012Validator(descriptors[tool].output_schema)
            validator.validate({"result": {"operation": operation, "result": saved}})
            assert not validator.is_valid({"result": {"operation": operation, "result": {**saved, "revision": ""}}})


@pytest.mark.asyncio
async def test_edit_preserves_exact_pairs_and_last_removal_does_not_reset(telemetry: McpTelemetryDependencies) -> None:
    async with client_with_groups(telemetry) as mapping_client:
        initial = await snapshot(mapping_client)
        saved = await apply(mapping_client, update(initial["revision"], "set", mappings=[OTHER, PAIR]))
        added = {**OTHER, "group_id": "admin"}
        edited = await apply(mapping_client, update(saved["revision"], "edit", remove=[OTHER], add=[SHARED, added]))
        assert edited["mappings"] == [PAIR, SHARED, added]
        assert edited == await snapshot(mapping_client)
        empty = await apply(mapping_client, update(edited["revision"], "edit", remove=edited["mappings"]))
        assert empty["source"] == "admin_override" and empty["mappings"] == []


@pytest.mark.asyncio
async def test_invalid_batch_reports_offending_input_and_leaves_snapshot_untouched(
    telemetry: McpTelemetryDependencies, subtests: pytest.Subtests,
) -> None:
    existing = {**PAIR, "external_value": "private-existing"}
    other = {**OTHER, "external_value": "private-other"}
    unknown = {"external_value": "private-unknown", "group_id": "private-group"}
    async with client_with_groups(telemetry) as mapping_client:
        initial = await snapshot(mapping_client)
        saved = await apply(mapping_client, update(initial["revision"], "set", mappings=[existing]))
        revision = saved["revision"]
        for request, path, reason, correction in (
            (update(revision, "set", mappings=[other, unknown]), "mappings.1.group_id", "unregistered_group", "list_groups"),
            (update(revision, "edit", add=[other, unknown]), "add.1.group_id", "unregistered_group", "list_groups"),
            (update(revision, "edit", add=[other, existing]), "add.1", "already_mapped", "already mapped"),
            (update(revision, "edit", remove=[existing, other]), "remove.1", "not_mapped", "not mapped"),
        ):
            with subtests.test(path=path, reason=reason):
                failure = await mapping_client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
                assert failure.is_error and failure.structured_content is None
                public = json.dumps(failure.meta) + "".join(block.model_dump_json() for block in failure.content)
                assert "private-" not in public and revision not in public
                guidance = failure.meta["computerlove.tech/umbod"]["guidance"]
                code = "unregistered_group" if reason == "unregistered_group" else "invalid_provider_group_mappings_edit"
                assert guidance["error"]["code"] == code
                issue, = guidance["error"]["issues"]
                assert issue["field"] == f"request.change.{path}"
                assert issue["reason"] == reason
                assert correction in issue["correction"].lower()
                if reason == "unregistered_group":
                    assert "registered group id" in issue["correction"].lower()
                assert guidance["recovery"]["retry"] == "after_correction"
                assert guidance["operation_state"] == "not_started"
        assert await snapshot(mapping_client) == saved


@pytest.mark.asyncio
async def test_invalid_changes_cannot_mutate_an_override(
    telemetry: McpTelemetryDependencies, subtests: pytest.Subtests,
) -> None:
    other = {**OTHER, "external_value": "private-other"}
    numeric = {"external_value": "private-number", "group_id": 987654321}
    async with client_with_groups(telemetry) as mapping_client:
        initial = await snapshot(mapping_client)
        saved = await apply(mapping_client, update(initial["revision"], "set", mappings=[PAIR]))
        revision = saved["revision"]
        for case, request in (
            ("overlap", update(revision, "edit", add=[other], remove=[other])),
            ("extra", update(revision, "set", mappings=[other], private_key="private-value")),
            ("numeric", update(revision, "set", mappings=[other, numeric])),
            ("blank", update(revision, "set", mappings=[other, {**PAIR, "external_value": " "}])),
        ):
            with subtests.test(case=case):
                failure = await mapping_client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
                assert failure.is_error and failure.structured_content is None
                guidance = failure.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["error"]["code"] == "invalid_arguments"
                public = json.dumps(failure.meta) + "".join(block.model_dump_json() for block in failure.content)
                for sentinel in ("private-", "private_key", str(numeric["group_id"]), revision):
                    assert sentinel not in public
        assert await snapshot(mapping_client) == saved


@pytest.mark.asyncio
async def test_stale_commands_require_inspection_even_for_identical_state(telemetry: McpTelemetryDependencies) -> None:
    async with client_with_groups(telemetry) as mapping_client:
        revision = (await snapshot(mapping_client))["revision"]
        saved = await apply(mapping_client, update(revision, "set", mappings=[PAIR]))
        for request in (update(revision, "set", mappings=[PAIR]), update(revision, "edit", add=[OTHER]), update(revision, "reset")):
            failure = await mapping_client.call_tool("admin_apply", {"request": request}, raise_on_error=False)
            assert failure.is_error
            guidance = failure.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["error"]["code"] == CONFLICT
            assert guidance["recovery"]["retry"] == "after_correction"
            assert READ in repr(failure.content)
            assert await snapshot(mapping_client) == saved


@pytest.mark.asyncio
async def test_facade_principal_must_be_authorized_before_mapping_access(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with client_with_groups(telemetry) as mapping_client:
        initial = await snapshot(mapping_client)
        saved = await apply(mapping_client, update(initial["revision"], "set", mappings=[PAIR]))
        revision = saved["revision"]
        with monkeypatch.context() as patch:
            patch.setattr("umbod.mcp.administrator.operation_facade.current_administrator_principal",
                          lambda claim: AdministratorPrincipal(memberships=("ordinary",)))
            for tool, request in (
                ("admin_discover", {"operation": SEARCH}), ("admin_inspect", {"operation": READ}),
                ("admin_apply", update(revision, "set", mappings=[])), ("admin_apply", update(revision, "reset")),
            ):
                response = await mapping_client.call_tool(tool, {"request": request}, raise_on_error=False)
                assert response.is_error and response.structured_content is None
                assert response.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "administrator_access_denied"
                assert revision not in repr(response.content)
        assert await snapshot(mapping_client) == saved


@pytest.mark.asyncio
async def test_storage_errors_do_not_report_default_or_success(
    telemetry: McpTelemetryDependencies, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with client_with_groups(telemetry) as mapping_client:
        initial = await snapshot(mapping_client)
        with monkeypatch.context() as patch:
            for method in ("get", "update"):
                patch.setattr(ProviderGroupMappingsService, method, AsyncMock(side_effect=SettingsStorageUnavailable()))
            for tool, request in (
                ("admin_inspect", {"operation": READ}), ("admin_apply", update(initial["revision"], "set", mappings=[])),
            ):
                failure = await mapping_client.call_tool(tool, {"request": request}, raise_on_error=False)
                assert failure.is_error and failure.structured_content is None
                assert "SettingsStorageUnavailable" not in repr(failure)
                guidance = failure.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["error"]["code"] == "settings_storage_unavailable"
                assert guidance["recovery"]["retry"] == "inspect_before_retry"
        assert await snapshot(mapping_client) == initial