from typing import Any

import pytest

from umbod.core.responses import OperationState, RetryAdvice, ToolErrorDetails, ToolResponseMetadataFactory
from umbod.mcp.responses.recovery import recovery_instructions
from umbod.mcp.responses.rendering import render_response_guidance


@pytest.mark.parametrize(
    ("tool_name", "arguments", "expected"),
    [
        ("get_filesystem_node", {}, "no filesystem write"),
        ("list_filesystem_children", {}, "no filesystem write"),
        ("filesystem_search_sharing_recipients", {}, "no filesystem write"),
        ("filesystem_share", {}, "manageable direct grants"),
        ("filesystem_browse", {"operation": "stat"}, "no filesystem write"),
        ("filesystem_browse", {"operation": "home"}, "home provisioning"),
        ("filesystem_browse", {"operation": "namespaces"}, "namespace"),
        ("create_filesystem_file", {}, "original parent"),
        ("create_filesystem_directory", {}, "original parent"),
        ("filesystem_replace_content", {}, "original file and its current revision"),
        ("filesystem_upload", {}, "original destination"),
        ("filesystem_begin_upload", {}, "staging session was created"),
        ("filesystem_complete_upload", {}, "same upload_id"),
        ("update_filesystem_node", {}, "original node UUID"),
        ("filesystem_delete_file", {}, "may delete without a prompt"),
    ],
)
def test_each_builtin_has_safe_model_visible_completed_recovery(
    tool_name: str, arguments: dict[str, Any], expected: str,
) -> None:
    instructions = recovery_instructions(tool_name, arguments, "operation_failed", OperationState.COMPLETED)
    metadata = ToolResponseMetadataFactory("release", "revision").failure(
        "request", error=ToolErrorDetails(code="operation_failed", message="The response failed.", issues=()),
        operation_state=OperationState.COMPLETED, retry=RetryAdvice.INSPECT_BEFORE_RETRY,
        instructions=instructions, notices=(),
    )

    visible = "\n".join(block.text for block in render_response_guidance(metadata))

    assert expected in visible
    assert "Do not retry automatically" in visible
    for instruction in instructions:
        assert instruction in visible


@pytest.mark.parametrize("state", [OperationState.UNKNOWN, OperationState.COMPLETED])
def test_upload_completion_does_not_invent_an_mcp_status_tool(state: OperationState) -> None:
    instructions = recovery_instructions("filesystem_complete_upload", {}, "filesystem_upload_conflict", state)
    text = " ".join(instructions)

    assert "GET /api/filesystem/uploads/{upload_id}" in text
    assert "normal authentication, not the transfer capability" in text
    assert "no MCP upload-status tool" in text
    assert "Pending status does not prove" in text
    assert "same upload_id" in text
    assert "do not begin a replacement" in text


def test_legacy_receipt_failure_does_not_promise_completion_replay_will_repair_it() -> None:
    instructions = recovery_instructions(
        "filesystem_complete_upload", {}, "filesystem_upload_receipt_unavailable", OperationState.UNKNOWN,
    )

    assert "cannot manufacture a verified receipt" in " ".join(instructions)
    assert "same upload_id" not in " ".join(instructions)


@pytest.mark.parametrize("operation, inspection, state", [
    ("update_connector_configuration", "read_connector_configuration", OperationState.UNKNOWN),
    ("check_connector_setup", "read_connector_configuration", OperationState.UNKNOWN),
    ("refresh_connector_discovery", "read_connector_authentication_status", OperationState.COMPLETED),
    ("delete_connector", "list_connectors", OperationState.UNKNOWN),
    ("update_personal_tools", "read_personal_tools", OperationState.COMPLETED),
    ("update_internal_tool_exposure", "read_internal_tool_exposure", OperationState.UNKNOWN),
    ("update_group_permissions", "read_group_permissions", OperationState.COMPLETED),
    ("create_namespace", "list_namespaces", OperationState.UNKNOWN),
    ("update_namespace", "list_namespaces", OperationState.COMPLETED),
    ("delete_namespace", "list_namespaces", OperationState.UNKNOWN),
    ("patch_group_grant", "read_group_grants", OperationState.COMPLETED),
])
def test_admin_apply_inspects_the_affected_target_before_retry(
    operation: str, inspection: str, state: OperationState,
) -> None:
    instructions = recovery_instructions(
        "admin_apply", {"request": {"operation": operation, "group_id": "private-id"}},
        "operation_failed", state,
    )
    assert inspection in " ".join(instructions)
    assert "private-id" not in " ".join(instructions)


@pytest.mark.parametrize("field, guidance", [
    ("delete_portable_target_binding", "Never retry deletion automatically"),
    ("proposal", "recover_setup"),
])
@pytest.mark.parametrize("state", [OperationState.UNKNOWN, OperationState.COMPLETED])
def test_configuration_variant_recovery(field: str, guidance: str, state: OperationState) -> None:
    instructions = recovery_instructions(
        "admin_apply", {"request": {"operation": "update_connector_configuration", field: {}}}, "operation_failed", state,
    )
    assert guidance in " ".join(instructions)


@pytest.mark.parametrize("desired_state", [{}, {"operations": []}])
def test_empty_connector_patch_is_described_as_read_only(desired_state: dict[str, Any]) -> None:
    instructions = recovery_instructions(
        "admin_apply", {"request": {
            "operation": "update_connector_configuration", "desired_state": desired_state,
        }}, "operation_failed", OperationState.UNKNOWN,
    )
    assert "No configuration write was requested" in " ".join(instructions)


def test_admin_apply_does_not_suggest_inspection_before_admission() -> None:
    assert recovery_instructions(
        "admin_apply", {"request": {"operation": "create_namespace"}},
        "invalid_arguments", OperationState.NOT_STARTED,
    ) == ()


def test_failed_approval_requires_renewed_user_intent_not_automatic_reconfirmation() -> None:
    text = " ".join(recovery_instructions(
        "filesystem_delete_file", {}, "filesystem_delete_approval_denied", OperationState.NOT_STARTED,
    ))

    assert "No deletion was authorized" in text
    assert "After decline or cancellation, stop" in text
    assert "renewed explicit user request" in text
    assert "Do not fabricate acceptance" in text


@pytest.mark.parametrize("tool_name", ["filesystem_begin_upload", "filesystem_browse"])
def test_recovery_never_reflects_submitted_values_or_unknown_metadata(tool_name: str) -> None:
    instructions = recovery_instructions(
        tool_name,
        {"operation": "secret-operation", "node_id": "secret-destination", "arbitrary-secret-key": "secret-payload"},
        "operation_failed", OperationState.UNKNOWN,
    )

    assert "secret" not in " ".join(instructions)


def test_permission_failure_after_session_creation_retains_staging_recovery() -> None:
    text = " ".join(recovery_instructions(
        "filesystem_begin_upload", {}, "filesystem_permission_denied", OperationState.COMPLETED,
    ))

    assert "A staging session was created" in text
    assert "Do not repeat filesystem_begin_upload automatically" in text
    assert "recovery through the existing MCP tools is unavailable" in text
    assert "discover and write on the parent directory" in text


def test_read_permission_failure_does_not_claim_creation_permissions_are_required() -> None:
    text = " ".join(recovery_instructions(
        "get_filesystem_node", {}, "filesystem_permission_denied", OperationState.UNKNOWN,
    ))

    assert "no filesystem write" in text
    assert "Ask the item owner or a namespace administrator" in text
    assert "Creating files requires" not in text


@pytest.mark.parametrize("operation, target, state", [
    ("ls", {"type": "root"}, OperationState.UNKNOWN),
    ("tree", {"type": "path", "path": "/private-secret"}, OperationState.COMPLETED),
    ("stat", {"type": "path", "path": "/private-secret"}, OperationState.UNKNOWN),
])
def test_personal_root_and_path_recovery_acknowledges_possible_namespace_provisioning(
    state: OperationState, operation: str, target: dict[str, str],
) -> None:
    instructions = " ".join(recovery_instructions(
        "filesystem_browse", {"operation": operation, "target": target}, "operation_failed", state,
    ))

    assert "Personal namespace provisioning may already have completed" in instructions
    assert "only your personal files" in instructions
    assert "no filesystem write" not in instructions
    assert "private-secret" not in instructions
