from uuid import uuid4

import pytest
from pydantic import ValidationError

from umbod.rest.filesystem.models import CreateDirectoryRequest
from umbod.rest.filesystem.sharing import SetDirectoryInheritanceRequest
from .http_support import SeededFilesystemHttp, create_shared_namespace
from .test_http_contract import BASE, BODY
from .test_sharing_routes import sharing_http as sharing_http


INDEPENDENT = {"inheritance": "independent"}
INHERIT = {"inheritance": "inherit"}
BOB = {"Authorization": "Bearer bob"}


@pytest.mark.parametrize("fields", [
    {"inheritance": None}, {"inheritance": "unknown"}, {**INDEPENDENT, "owner": "alice"},
])
def test_creation_and_mode_inputs_are_closed(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CreateDirectoryRequest.model_validate({**BODY, **fields})
    with pytest.raises(ValidationError):
        SetDirectoryInheritanceRequest.model_validate(fields)


def test_created_mode_and_authorized_edit_share_one_policy_revision(sharing_http: SeededFilesystemHttp) -> None:
    client = sharing_http.client
    namespace = create_shared_namespace(sharing_http, "read_write")
    created = client.post(f"{BASE}/nodes/{namespace.root_node_id}/directories", json={**BODY, **INDEPENDENT})
    assert created.status_code == 201
    assert created.json()["inheritance"] == "independent"
    path = f"{BASE}/nodes/{created.json()['id']}"
    assert client.get(path, headers=BOB).status_code == 403
    policy = path + "/access"
    initial = client.get(policy, params={"recipient_type": "group"})
    assert initial.json()["inheritance"] == "independent"
    assert initial.json()["can_edit_inheritance"] is True
    assert initial.json()["grants"] == []
    headers = {"If-Match": initial.headers["etag"]}
    mode = policy + "/inheritance"
    assert client.put(mode, json=INHERIT).status_code == 428
    assert client.put(mode, json=INHERIT, headers={"If-Match": "*"}).status_code == 422
    changed = client.put(mode, json=INHERIT, headers=headers)
    assert changed.status_code == 200
    assert changed.headers["etag"] != initial.headers["etag"]
    assert changed.json()["inheritance"] == "inherit"
    assert changed.headers["etag"] == '"' + changed.json()["revision"] + '"'
    assert changed.json() == {**client.get(policy).json(), "visible_to": created.json()["visible_to"]}
    assert client.get(path, headers=BOB).json()["permissions"]["can_write"]
    assert client.put(mode, json=INDEPENDENT, headers=headers).status_code == 412
    assert client.put(policy, params={"recipient_type": "group"}, json={"grants": []}, headers=headers).status_code == 412
    current = {"If-Match": changed.headers["etag"], **BOB}
    denied = client.put(mode, json=INDEPENDENT, headers=current)
    missing = client.put(f"{BASE}/nodes/{uuid4()}/access/inheritance", json=INDEPENDENT, headers=current)
    assert denied.status_code == missing.status_code == 403
    assert denied.json() == missing.json()
    assert "etag" not in denied.headers


def test_personal_creation_and_transition_cannot_set_boundaries(sharing_http: SeededFilesystemHttp) -> None:
    client = sharing_http.client
    path = f"{BASE}/nodes/{sharing_http.home_id}/directories"
    denied = client.post(path, json={**BODY, **INDEPENDENT})
    assert denied.status_code == 422
    assert denied.json()["detail"]["code"] == "filesystem_sharing_invalid"
    created = client.post(path, json=BODY)
    assert created.status_code == 201
    policy = f"{BASE}/nodes/{created.json()['id']}/access"
    before = client.get(policy)
    assert before.json()["inheritance"] is None
    assert not before.json()["can_edit_inheritance"]
    response = client.put(policy + "/inheritance", json=INDEPENDENT, headers={"If-Match": before.headers["etag"]})
    assert response.status_code == 403
