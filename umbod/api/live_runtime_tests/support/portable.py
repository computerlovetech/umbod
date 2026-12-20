from pathlib import Path
from typing import Any

import httpx2
from fastmcp.client.client import CallToolResult

from live_runtime_tests.support.mcp import checked


_SETTINGS = "/api/admin/system-settings/portable-connectors"
_CATALOG = "/api/admin/connectors/portable"
_INVENTORY = "/api/admin/connectors/inventory?kind=portable"
_CREATE = "portable_connector_create_draft"
_LIST = "portable_connector_list_drafts"
_READ = "portable_connector_read_draft"
_SAVE = "portable_connector_save_revision"
_VALIDATE = "portable_connector_validate_revision"
_SUBMIT = "portable_connector_submit_revision"
_DRAFT_TOOLS = {_CREATE, _LIST, _READ, _SAVE, _VALIDATE, _SUBMIT}
_ADMIN_ISSUER = "https://identity.personal-runtime.kind.invalid/"
_FIXTURE_DIRECTORY = (
    Path(__file__).resolve().parents[2]
    / "tests/umbod/infrastructure/portable_connectors/fixtures"
)
_SOURCE_FIXTURE = _FIXTURE_DIRECTORY / "issue_tracker.py"
_CONFIGURATION_PROBE = _FIXTURE_DIRECTORY / "configuration_probe.py"


def configuration_changes(form: dict[str, Any], **http_targets: object) -> dict[str, object]:
    authentication = form["http_authentication"]
    return {
        "expected_revision": form["revision"],
        "expected_active_revision_id": authentication["active_revision_id"],
        "http_targets": http_targets,
        "expected_http_versions": {
            target["target_id"]: target["version"] for target in authentication["targets"]
            if target["target_id"] in http_targets and "version" in target
        },
    }


def portable_authoring_enabled(api: httpx2.Client) -> bool:
    snapshot = checked(api.get(_SETTINGS))
    value = next(item["value"] for item in snapshot["settings"] if item["key"] == "enabled")
    assert isinstance(value, bool)
    return value


def set_portable_authoring(api: httpx2.Client, enabled: bool) -> None:
    current = checked(api.get(_SETTINGS))
    updated = checked(api.patch(_SETTINGS, json={
        "expected_revision": current["revision"],
        "operations": [{"operation": "set", "key": "enabled", "value": enabled}],
    }))
    setting = next(item for item in updated["settings"] if item["key"] == "enabled")
    assert setting["value"] is enabled


def failure_code(result: CallToolResult) -> str:
    assert result.is_error and result.structured_content is None
    assert result.meta is not None
    return str(result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"])
