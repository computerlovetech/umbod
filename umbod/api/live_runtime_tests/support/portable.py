from pathlib import Path

from fastmcp.client.client import CallToolResult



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


def failure_code(result: CallToolResult) -> str:
    assert result.is_error and result.structured_content is None
    assert result.meta is not None
    return str(result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"])
