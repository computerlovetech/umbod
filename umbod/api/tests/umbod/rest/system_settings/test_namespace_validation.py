import json

import pytest
from fastapi.testclient import TestClient

_FILESYSTEM = "/api/admin/system-settings/filesystem"
_PORTABLE = "/api/admin/system-settings/portable-connectors"
_FIELD = "require_mcp_file_deletion_approval"
_RESET = {"operation": "reset", "key": _FIELD}
_SET = {"operation": "set", "key": _FIELD, "value": True}
_BODY = {"expected_revision": "private-revision", "operations": [_RESET]}


def test_malformed_or_legacy_patch_is_redacted(
    validation_client: TestClient, admin_headers: dict[str, str], subtests: pytest.Subtests,
) -> None:
    initial = validation_client.get(_FILESYSTEM, headers=admin_headers).json()
    cases = [
        ("empty", ""), ("truncated", "{"), ("invalid-utf8", b'{"private":"\xff"}'),
        ("null", "null"), ("empty-object", "{}"), ("legacy-enabled", '{"enabled":true}'),
        ("legacy-reset", json.dumps({_FIELD: {"operation": "reset"}})),
        ("missing-revision", json.dumps({"operations": [_RESET]})),
        ("empty-revision", json.dumps({**_BODY, "expected_revision": ""})),
        ("numeric-revision", json.dumps({**_BODY, "expected_revision": 5})),
        ("oversized-json-integer", '{"expected_revision":' + "9" * 5000 + "}"),
        ("excessive-json-nesting", "[" * 2000 + "]" * 2000),
        ("missing-operations", json.dumps({"expected_revision": "private-revision"})),
        ("empty-operations", json.dumps({**_BODY, "operations": []})),
        ("extra-field", json.dumps({**_BODY, "private-field": "private-value"})),
        ("duplicate-revision", '{"expected_revision":"private","expected_revision":"private","operations":[{"operation":"reset","key":"require_mcp_file_deletion_approval"}]}'),
    ]
    for case, body in cases:
        with subtests.test(case=case):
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


def test_invalid_operations_are_redacted_and_preserve_override(
    validation_client: TestClient, admin_headers: dict[str, str], subtests: pytest.Subtests,
) -> None:
    revision = validation_client.get(_FILESYSTEM, headers=admin_headers).json()["revision"]
    saved = validation_client.patch(
        _FILESYSTEM,
        json={"expected_revision": revision, "operations": [{**_SET, "value": False}]},
        headers=admin_headers,
    ).json()
    for operations in [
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
    ]:
        with subtests.test(operations=operations):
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
