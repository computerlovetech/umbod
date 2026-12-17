import pytest
from fastapi.testclient import TestClient


@pytest.mark.parametrize(("path", "method"), [
    ("/api/admin/system-settings/filesystem", "PATCH"),
    ("/api/admin/agent-behaviour/configuration", "PUT"),
])
def test_internal_tool_exposure_is_independent_and_revisioned(
    client: TestClient, admin_headers: dict[str, str], member_headers: dict[str, str], path: str, method: str,
) -> None:
    original = client.get(path, headers=admin_headers).json()
    url = f"{path}?include=exposure"
    direct = {"mode": "direct", "groups": {}}
    assert client.get(url, headers=admin_headers).json() == {"exposure": {"revision": 0, "policy": direct}}
    policy = {"mode": "code_mode", "groups": {}}
    body = {"operation": "set_tool_exposure", "expected_revision": 0, "policy": policy}
    assert client.get(url, headers=member_headers).status_code == 403
    assert client.request(method, path, headers=member_headers, json=body).status_code == 403
    invalid = {**body, "policy": {"mode": "direct", "groups": {"missing": {"mode": "code_mode"}}}}
    assert client.request(method, path, headers=admin_headers, json=invalid).status_code == 422
    saved = client.request(method, path, headers=admin_headers, json=body)
    assert saved.status_code == 200
    assert saved.json() == {"exposure": {"revision": 1, "policy": policy}}
    assert client.get(url, headers=admin_headers).json() == saved.json()
    assert client.get(path, headers=admin_headers).json() == original
    stale = client.request(method, path, headers=admin_headers, json=body)
    assert stale.status_code == 409
    assert stale.json()["detail"]["current"] == saved.json()["exposure"]
    repeated = client.request(method, path, headers=admin_headers, json={**body, "expected_revision": 1})
    assert repeated.json() == saved.json()
    reset = client.request(method, path, headers=admin_headers, json={**body, "policy": direct, "expected_revision": 1})
    assert reset.json() == {"exposure": {"revision": 2, "policy": direct}}
