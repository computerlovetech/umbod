import json

import pytest
from fastapi.testclient import TestClient

_FILESYSTEM = "/api/admin/system-settings/filesystem"
_PORTABLE = "/api/admin/system-settings/portable-connectors"
_FIELD = "require_mcp_file_deletion_approval"
_RESET = {"operation": "reset", "key": _FIELD}
_SET = {"operation": "set", "key": _FIELD, "value": True}
_BODY = {"expected_revision": "private-revision", "operations": [_RESET]}


@pytest.mark.parametrize(
    "body",
    [
        "", "{", b'{"private":"\xff"}', "null", "{}", '{"enabled":true}',
        json.dumps({_FIELD: {"operation": "reset"}}),
        json.dumps({"operations": [_RESET]}),
        json.dumps({**_BODY, "expected_revision": ""}),
        json.dumps({**_BODY, "expected_revision": 5}),
        pytest.param('{"expected_revision":' + "9" * 5000 + "}", id="oversized-json-integer"),
        pytest.param("[" * 2000 + "]" * 2000, id="excessive-json-nesting"),
        json.dumps({"expected_revision": "private-revision"}),
        json.dumps({**_BODY, "operations": []}),
        json.dumps({**_BODY, "private-field": "private-value"}),
        '{"expected_revision":"private","expected_revision":"private","operations":[{"operation":"reset","key":"require_mcp_file_deletion_approval"}]}',
    ],
)
def test_malformed_or_legacy_patch_is_redacted(
    validation_client: TestClient, admin_headers: dict[str, str], body: str | bytes
) -> None:
    initial = validation_client.get(_FILESYSTEM, headers=admin_headers).json()
    response = validation_client.patch(
        _FILESYSTEM, content=body, headers={**admin_headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private" not in response.text
    issues = response.json()["detail"]
    assert isinstance(issues, list) and issues
    assert all(issue["msg"] == "Invalid settings request" for issue in issues)
    assert validation_client.get(_FILESYSTEM, headers=admin_headers).json() == initial


@pytest.mark.parametrize(
    "operations",
    [
        [None], [{}], [{"operation": "set", "key": _FIELD}],
        [{"operation": "private-operation", "key": _FIELD}],
        [{**_SET, "private-field": "private-value"}],
        [{**_RESET, "private-field": "private-value"}],
        [{**_RESET, "value": None}],
        [{**_RESET, "value": False}],
        [{**_SET, "value": "false"}],
        [{**_SET, "value": 0}],
        [{**_SET, "value": None}],
        [{**_SET, "value": float("nan")}],
        [_SET, _RESET],
        [_SET, {**_SET, "key": "private-key"}],
        [{**_SET, "key": "enabled"}],
    ],
)
def test_invalid_operations_are_redacted_and_preserve_override(
    validation_client: TestClient, admin_headers: dict[str, str], operations: list[object]
) -> None:
    revision = validation_client.get(_FILESYSTEM, headers=admin_headers).json()["revision"]
    saved = validation_client.patch(
        _FILESYSTEM,
        json={"expected_revision": revision, "operations": [{**_SET, "value": False}]},
        headers=admin_headers,
    ).json()
    response = validation_client.patch(
        _FILESYSTEM,
        content=json.dumps({"expected_revision": saved["revision"], "operations": operations}),
        headers={**admin_headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private" not in response.text
    assert saved["revision"] not in response.text
    assert response.json()["detail"]
    for issue in response.json()["detail"]:
        assert set(issue) == {"loc", "type", "msg"}
        assert issue["msg"] == "Invalid settings request"
    assert validation_client.get(_FILESYSTEM, headers=admin_headers).json() == saved


@pytest.mark.parametrize(
    "operation",
    [
        {"operation": "reset", "key": "enabled"},
        {"operation": "set", "key": "enabled", "value": "true"},
        {"operation": "set", "key": "enabled", "value": 0},
        {"operation": "set", "key": "enabled", "value": None},
        {"operation": "set", "key": "enabled", "value": True, "private": True},
    ],
)
def test_portable_only_accepts_strict_set(
    validation_client: TestClient, admin_headers: dict[str, str], operation: dict[str, object]
) -> None:
    initial = validation_client.get(_PORTABLE, headers=admin_headers).json()
    response = validation_client.patch(
        _PORTABLE, headers=admin_headers,
        json={"expected_revision": initial["revision"], "operations": [operation]},
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert "private" not in response.text
    assert validation_client.get(_PORTABLE, headers=admin_headers).json() == initial
