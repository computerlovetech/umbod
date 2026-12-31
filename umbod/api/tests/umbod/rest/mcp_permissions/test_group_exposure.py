from fastapi.testclient import TestClient

from tests.support.explicit_group_grants import register_group_instance
from umbod.core.persistence import PersistenceRuntime


_ADMIN = {"Authorization": "Bearer test-grant-administrator"}
_PROVIDERS = {
    "filesystem": "Filesystem",
    "agent-behaviour": "Agent diagnostics",
    "administrator": "Administration",
    "sdk-authoring": "SDK connector authoring",
}
_CHANGE = {"provider_key": "internal:filesystem", "expected_revision": 0, "mode": "deferred"}


def _register(client: TestClient, runtime: PersistenceRuntime, name: str) -> str:
    assert client.portal is not None
    group = client.portal.call(register_group_instance, runtime.database, name)
    return f"/api/admin/permissions/targets/group/{group.instance_id}/tool-exposure"


def test_provider_revision_is_shared_but_group_overrides_are_private(
    grant_client: TestClient, grant_runtime: PersistenceRuntime,
) -> None:
    client = grant_client
    staff = _register(client, grant_runtime, "staff")
    private = _register(client, grant_runtime, "private-group")
    initial = client.get(staff, headers=_ADMIN)
    assert initial.status_code == 200
    assert initial.headers["Cache-Control"] == "no-store"
    providers = [
        {
            "name": name, "key": f"internal:{name}", "display_name": label,
            "modes": ["direct", "deferred", "code_mode"], "group_overrides": True,
            "default_mode": "code_mode", "mode": "inherit", "revision": 0,
        }
        for name, label in _PROVIDERS.items()
    ]
    assert initial.json() == {
        "target": {"kind": "group", "target_id": staff.split("/")[-2]},
        "group_id": "staff", "providers": providers, "overrides": [],
    }
    assert client.patch(private, json={**_CHANGE, "mode": "direct"}, headers=_ADMIN).status_code == 204
    conflict = client.patch(staff, json=_CHANGE, headers=_ADMIN)
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": {"code": "tool_exposure_revision_conflict"}}
    assert conflict.headers["Cache-Control"] == "no-store"
    for revision, mode, next_mode in ((1, "inherit", "deferred"), (2, "deferred", "inherit")):
        current = client.get(staff, headers=_ADMIN).json()
        assert current == {
            **initial.json(), "providers": [{**providers[0], "revision": revision, "mode": mode}, *providers[1:]],
        }
        change = {**_CHANGE, "expected_revision": current["providers"][0]["revision"], "mode": next_mode}
        saved = client.patch(staff, headers=_ADMIN, json=change)
        assert saved.status_code == 204
        assert saved.content == b""
        assert saved.headers["Cache-Control"] == "no-store"
    assert client.get(staff, headers=_ADMIN).json() == {
        **initial.json(), "providers": [{**providers[0], "revision": 3}, *providers[1:]],
    }
    assert client.get(private, headers=_ADMIN).json()["providers"] == [
        {**providers[0], "revision": 3, "mode": "direct"}, *providers[1:],
    ]


def test_rejected_provider_changes_leave_the_whole_snapshot_unchanged(
    grant_client: TestClient, grant_runtime: PersistenceRuntime,
) -> None:
    client = grant_client
    path = _register(client, grant_runtime, "staff")
    before = client.get(path, headers=_ADMIN).raise_for_status().json()
    member = {"Authorization": "Bearer member"}
    for response in (client.get(path, headers=member), client.patch(path, headers=member, json=_CHANGE)):
        assert response.status_code == 403
        assert response.json() == {"detail": "Forbidden"}
    for key in ("connector:private", "internal:unknown"):
        rejected = client.patch(path, headers=_ADMIN, json={**_CHANGE, "provider_key": key})
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": {"code": "invalid_provider_key"}}
    for change in (
        {"mode": "private-mode"}, {"expected_revision": True},
        {"policy": {"mode": "direct", "groups": {"private": {"mode": "deferred"}}}},
    ):
        rejected = client.patch(path, headers=_ADMIN, json={**_CHANGE, **change})
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": "Invalid permission grant"}
    assert client.get(path, headers=_ADMIN).json() == before
