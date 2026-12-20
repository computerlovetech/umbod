import pytest
from fastapi.testclient import TestClient


_PATH = "/api/admin/system-settings/internal-providers"
_PROVIDERS = {
    "filesystem": "Filesystem",
    "agent-behaviour": "Agent diagnostics",
    "administrator": "Administration",
    "portable-authoring": "Portable connector authoring",
}
_DIRECT = {"mode": "direct", "groups": {}}


def test_only_administrators_can_list_configurable_internal_providers(
    client: TestClient, admin_headers: dict[str, str], member_headers: dict[str, str],
) -> None:
    assert client.get(_PATH, headers=member_headers).status_code == 403
    response = client.get(_PATH, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {"providers": [
        {
            "name": name, "key": f"internal:{name}", "display_name": label,
            "modes": ["direct", "deferred", "code_mode"], "group_overrides": True,
        }
        for name, label in _PROVIDERS.items()
    ]}


def test_internal_exposure_openapi_uses_only_the_provider_path_parameter(
    client: TestClient, admin_headers: dict[str, str],
) -> None:
    schema = client.get("/api/admin/openapi.json", headers=admin_headers).json()
    path = schema["paths"]["/system-settings/internal-providers/{name}/exposure"]
    for method in ("get", "patch"):
        parameter, = path[method]["parameters"]
        assert parameter["in"] == "path"
        assert parameter["name"] == "name"
        assert set(parameter["schema"]["enum"]) == _PROVIDERS.keys()
        response = path[method]["responses"]["200"]["content"]["application/json"]
        assert response["schema"]["$ref"] == "#/components/schemas/ExposureResponse"
    body = path["patch"]["requestBody"]["content"]["application/json"]
    assert body["schema"]["$ref"] == "#/components/schemas/SetToolExposure"


@pytest.mark.parametrize("name", _PROVIDERS)
def test_internal_tool_exposure_is_independent_and_revisioned(
    client: TestClient, admin_headers: dict[str, str], name: str,
) -> None:
    url = f"{_PATH}/{name}/exposure"
    initial = {"exposure": {"revision": 0, "policy": _DIRECT}}
    assert client.get(url, headers=admin_headers).json() == initial
    assert client.post("/api/admin/groups", headers=admin_headers, json={"group_id": "staff"}).is_success
    policy = {"mode": "direct", "groups": {"staff": {"mode": "deferred"}}}
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}
    saved = client.patch(url, headers=admin_headers, json=body)
    assert saved.status_code == 200
    assert saved.json() == {"exposure": {"revision": 1, "policy": policy}}
    assert client.get(url, headers=admin_headers).json() == saved.json()
    for other in _PROVIDERS.keys() - {name}:
        assert client.get(f"{_PATH}/{other}/exposure", headers=admin_headers).json() == initial
    stale = client.patch(url, headers=admin_headers, json=body)
    assert stale.status_code == 409
    assert stale.json()["detail"] == {"code": "tool_exposure_revision_conflict", "current": saved.json()["exposure"]}
    repeated = client.patch(url, headers=admin_headers, json={**body, "expected_revision": 1})
    assert repeated.json() == saved.json()
    reset = client.patch(url, headers=admin_headers, json={**body, "policy": _DIRECT, "expected_revision": 1})
    assert reset.json() == {"exposure": {"revision": 2, "policy": _DIRECT}}


def test_stale_group_instance_cannot_write_a_builtin_override(client: TestClient, admin_headers: dict[str, str]) -> None:
    url = f"{_PATH}/filesystem/exposure"
    assert client.post("/api/admin/groups", headers=admin_headers, json={"group_id": "staff"}).is_success
    policy = {"mode": "direct", "groups": {"staff": {"mode": "deferred"}}}
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}
    rejected = client.patch(url, headers={**admin_headers, "Group-Instance": "0" * 32}, json=body)
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "group_instance_changed"
    assert client.get(url, headers=admin_headers).json()["exposure"]["revision"] == 0
    headers = client.get("/api/admin/permissions/group-grants?group_id=staff", headers=admin_headers).headers
    accepted = client.patch(url, headers={**admin_headers, "Group-Instance": headers["Group-Instance"]}, json=body)
    assert accepted.json()["exposure"]["policy"] == policy


def test_members_cannot_read_or_change_internal_exposure(client: TestClient, member_headers: dict[str, str]) -> None:
    url = f"{_PATH}/administrator/exposure"
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": _DIRECT}
    assert client.get(url, headers=member_headers).status_code == 403
    assert client.patch(url, headers=member_headers, json=body).status_code == 403


def test_unknown_internal_providers_are_rejected(client: TestClient, admin_headers: dict[str, str]) -> None:
    url = f"{_PATH}/unknown/exposure"
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": _DIRECT}
    assert client.get(url, headers=admin_headers).status_code == 422
    assert client.patch(url, headers=admin_headers, json=body).status_code == 422


@pytest.mark.parametrize("policy", [
    {"mode": "direct", "groups": {"missing": {"mode": "code_mode"}}},
    {"mode": "hidden", "groups": {}},
    {"mode": "deferred", "groups": {}},
])
def test_invalid_exposure_leaves_revision_unchanged(
    client: TestClient, admin_headers: dict[str, str], policy: dict[str, object],
) -> None:
    url = f"{_PATH}/portable-authoring/exposure"
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}
    assert client.patch(url, headers=admin_headers, json=body).status_code == 422
    assert client.get(url, headers=admin_headers).json() == {"exposure": {"revision": 0, "policy": _DIRECT}}
