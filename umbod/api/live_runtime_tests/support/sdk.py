from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from fastmcp.client.client import CallToolResult

from live_runtime_tests.support.deletion import workspace_headers
from live_runtime_tests.support.mcp import checked


_SETTINGS = "/api/admin/system-settings/sdk-connectors"
CATALOG = "/api/admin/connectors/sdk"
INVENTORY = "/api/admin/connectors/inventory?kind=sdk"
CREATE = "sdk_connector_create_draft"
LIST = "sdk_connector_list_drafts"
READ = "sdk_connector_read_draft"
SAVE = "sdk_connector_save_revision"
VALIDATE = "sdk_connector_validate_revision"
SUBMIT = "sdk_connector_submit_revision"
DRAFT_TOOLS = frozenset({CREATE, LIST, READ, SAVE, VALIDATE, SUBMIT})
ADMIN_ISSUER = "https://identity.personal-runtime.kind.invalid/"
FIXTURE_DIRECTORY = (
    Path(__file__).resolve().parents[2]
    / "tests/umbod/infrastructure/sdk_connectors/fixtures"
)
SOURCE_FIXTURE = FIXTURE_DIRECTORY / "issue_tracker.py"
CONFIGURATION_PROBE = FIXTURE_DIRECTORY / "configuration_probe.py"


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


_REVIEWS = "/api/admin/action-reviews"


def request_configuration_review(
    api: httpx2.Client, form: dict[str, Any], changes: dict[str, Any],
) -> httpx2.Response:
    return api.post(f"{_REVIEWS}/sdk-bindings", headers=workspace_headers(), json={
        "operation": "save_sdk_bindings", "connector_id": form["resource"]["id"], "changes": changes,
    })


@dataclass(frozen=True)
class ConfigurationReview:
    interaction_id: str
    target: dict[str, Any]
    changes: dict[str, Any] = field(repr=False)

    def approve(self, api: httpx2.Client) -> dict[str, Any]:
        path = f"{_REVIEWS}/{self.interaction_id}/sdk-bindings"
        result = checked(api.post(path, headers=workspace_headers(), json={
            "decision": "approve", "connector_id": self.target["connector_id"], "changes": self.changes,
        }))
        assert result["interaction_id"] == self.interaction_id
        assert checked(api.get(path, headers=workspace_headers())) == result
        return result

    def save(self, api: httpx2.Client) -> dict[str, Any]:
        result = self.approve(api)
        assert result["status"] == result["mutation"] == "completed"
        assert result["receipt"] == {**self.target, "saved": True}
        return checked(api.get(f"{CATALOG}/{self.target['connector_id']}/configuration"))


def prepare_configuration(
    api: httpx2.Client, form: dict[str, Any], changes: dict[str, Any],
) -> ConfigurationReview:
    pending = checked(request_configuration_review(api, form, changes))
    targets = changes["http_targets"]
    target = {
        "connector_id": form["resource"]["id"], "active_revision_id": changes["expected_active_revision_id"],
        "removed": sorted(name for name, value in targets.items() if value is None),
        "updated": sorted(name for name, value in targets.items() if value is not None),
        "settings": "replace" if "configuration" in changes else "unchanged",
    }
    assert pending["status"] == "pending" and pending["target"] == target
    assert pending["mutation"] == "not_started" and pending["receipt"] is None
    return ConfigurationReview(pending["interaction_id"], target, changes)


def sdk_authoring_enabled(api: httpx2.Client) -> bool:
    snapshot = checked(api.get(_SETTINGS))
    value = next(item["value"] for item in snapshot["settings"] if item["key"] == "enabled")
    assert isinstance(value, bool)
    return value


def set_sdk_authoring(api: httpx2.Client, enabled: bool) -> None:
    current = checked(api.get(_SETTINGS))
    updated = checked(api.patch(_SETTINGS, json={
        "expected_revision": current["revision"],
        "operations": [{"operation": "set", "key": "enabled", "value": enabled}],
    }))
    setting = next(item for item in updated["settings"] if item["key"] == "enabled")
    assert setting["value"] is enabled


@contextmanager
def authoring(api: httpx2.Client) -> Iterator[None]:
    assert not sdk_authoring_enabled(api)
    set_sdk_authoring(api, True)
    try:
        yield
    finally:
        set_sdk_authoring(api, False)


def business_schema(inner: dict[str, object]) -> dict[str, object]:
    return {
        "type": "object", "properties": {"result": inner},
        "required": ["result"], "additionalProperties": False,
    }


def failure_code(result: CallToolResult) -> str:
    assert result.is_error and result.structured_content is None
    assert result.meta is not None
    return str(result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"])
