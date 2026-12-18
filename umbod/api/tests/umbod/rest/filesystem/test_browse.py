from uuid import uuid4

import pytest

from .conftest import FilesystemHttp, SeededFilesystemHttp
from .test_content import upload_file
from .test_http_contract import BASE


def create_folder(http: FilesystemHttp, parent_id: str, name: str) -> dict[str, object]:
    response = http.client.post(f"{BASE}/nodes/{parent_id}/directories", json={
        "name": name, "metadata": {"content_type": {}, "attributes": {}},
    })
    assert response.status_code == 201
    return response.json()


def test_children_pages_preserve_enriched_summaries_and_recheck_access(filesystem_http: SeededFilesystemHttp) -> None:
    client = filesystem_http.client
    root = filesystem_http.home_id
    for name in ("b", "a"):
        create_folder(filesystem_http, root, name)
    path = f"{BASE}/nodes/{root}/children"
    complete = client.get(path).json()["nodes"]
    first = client.get(path, params={"page_size": 1})
    assert first.headers["cache-control"] == "no-store"
    assert first.json()["items"] == complete[:1]
    params = {"page_size": 1, "cursor": first.json()["page"]["next_cursor"]}
    last = client.get(f"{BASE}/nodes/{root.upper()}/children", params=params)
    assert last.json() == {"items": complete[1:], "page": {"next_cursor": None, "has_more": False}}
    denied = client.get(path, params=params, headers={"Authorization": "Bearer outsider"})
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "filesystem_permission_denied"
    create_folder(filesystem_http, root, "c")
    stale = client.get(path, params=params)
    assert stale.status_code == 422
    assert stale.json()["detail"]["issues"] == [{"path": "query.cursor", "code": "invalid_cursor"}]


def test_browse_openapi_describes_optional_uuid_target(filesystem_http: FilesystemHttp) -> None:
    schema = filesystem_http.client.get("/api/me/openapi.json").json()
    operation = schema["paths"]["/filesystem/browse"]["get"]
    assert operation["parameters"] == [{
        "name": "node_id", "in": "query", "required": False,
        "description": "Node to browse; omit to browse personal files.",
        "schema": {"type": "string", "format": "uuid"},
    }]


def test_browse_omitted_target_returns_canonical_root_contract(filesystem_http: FilesystemHttp) -> None:
    client = filesystem_http.client
    root = client.get(f"{BASE}/browse").json()["node"]
    folder = create_folder(filesystem_http, root["id"], "folder")
    response = client.get(f"{BASE}/browse")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {"node", "breadcrumbs", "entries", "capabilities", "truncated"}
    assert body["node"] == root
    assert body["entries"] == [folder]
    assert body["truncated"] is False
    assert body["breadcrumbs"] == {"items": [{"id": root["id"], "name": root["name"], "kind": "directory"}], "complete": True}
    assert body["capabilities"][0] == {
        "node_id": root["id"], "rename": False, "move": False, "edit_description": True,
        "delete": False, "share": False, "upload": True, "create_directory": True,
    }


def test_browse_file_inspection_returns_no_entries_or_content(filesystem_http: FilesystemHttp) -> None:
    client = filesystem_http.client
    root = client.get(f"{BASE}/browse").json()["node"]["id"]
    uploaded = upload_file(client, f"{BASE}/nodes/{root}/uploads", "file", b"private file content")
    assert uploaded.status_code == 201
    node = uploaded.json()
    response = client.get(f"{BASE}/browse", params={"node_id": node["id"]})
    assert response.status_code == 200
    body = response.json()
    assert body["node"] == node
    assert body["entries"] == []
    assert body["capabilities"] == [{
        "node_id": node["id"], "rename": True, "move": True, "edit_description": True,
        "delete": True, "share": True, "upload": False, "create_directory": False,
    }]
    assert "private file content" not in response.text
    assert "content" not in body["node"]


@pytest.mark.parametrize("raw", ["", "not-a-uuid", "null"])
def test_browse_rejects_invalid_query_uuid(filesystem_http: FilesystemHttp, raw: str) -> None:
    response = filesystem_http.client.get(f"{BASE}/browse", params={"node_id": raw})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "node_id"]


def test_browse_missing_and_denied_targets_are_indistinguishable(filesystem_http: FilesystemHttp) -> None:
    root = filesystem_http.client.get(f"{BASE}/browse").json()["node"]["id"]
    target = create_folder(filesystem_http, root, "private")
    responses = [filesystem_http.client.get(f"{BASE}/browse", params={"node_id": node_id},
                headers={"Authorization": "Bearer outsider"}) for node_id in (target["id"], str(uuid4()))]
    assert responses[0].status_code == responses[1].status_code == 403
    assert responses[0].json() == responses[1].json()


def test_mutation_rechecks_revoked_write_after_browse_projection(filesystem_http: FilesystemHttp) -> None:
    from .conftest import create_shared_namespace, replace_shared_access

    client = filesystem_http.client
    namespace = create_shared_namespace(filesystem_http, "read_write")
    target = create_folder(filesystem_http, str(namespace.root_node_id), "target")
    initial = client.get(f"{BASE}/browse", params={"node_id": target["id"]}).json()
    assert initial["capabilities"][0]["rename"] is True
    replace_shared_access(filesystem_http, namespace, "read")
    patch = client.patch(f"{BASE}/nodes/{target['id']}", json={"name": "forbidden"},
                         headers={"Authorization": "Bearer bob", "If-Match": f'"{target["revision"]}"'})
    assert patch.status_code == 403
    refreshed = client.get(f"{BASE}/browse", params={"node_id": target["id"]}, headers={"Authorization": "Bearer bob"}).json()
    assert refreshed["capabilities"][0]["rename"] is False
    assert refreshed["node"]["name"] == "target"
