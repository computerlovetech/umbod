from collections.abc import Iterator
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.umbod.rest.connectors.deletion_review_http import REVIEWS as CONNECTOR_REVIEWS
from tests.umbod.rest.groups.deletion_review_http import REVIEWS
from umbod.config import AdminAuthConfig, AppConfig
from umbod.config.defaults import PUBLIC_SITE_ORIGIN
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER
from umbod.core.filesystem.namespaces import CreateSharedNamespace, SharedNamespaceView
from umbod.infrastructure import create_filesystem_namespace_management
from umbod.rest.action_reviews import PrepareNamespaceReview
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.main import create_app

from ..filesystem.http_support import AcceptedTestVerifier, FilesystemHttp, filesystem_client
from ..filesystem.test_content import upload_file
from .test_namespace_administration import PATH
from .test_namespace_administration import namespace_settings as namespace_settings

BASE = "/api/me/filesystem"
WEB = {"Origin": PUBLIC_SITE_ORIGIN, "X-Umbod-Web-Request": "1"}
CURRENT = {"operation": "delete_namespace", "expected_revision": 1, "expected_root_revision": 1}


class LocalIssuerVerifier(AcceptedTestVerifier):
    def verify(self, token: str) -> JwtClaims:
        return JwtClaims(claims={
            **super().verify(token).claims, "iss": LOCAL_DEVELOPMENT_ISSUER,
            "groups": [] if token == "bob" else ["umbod-admins"],
        })


@pytest.fixture
def namespace_http(namespace_settings: AppConfig) -> Iterator[FilesystemHttp]:
    settings = namespace_settings.model_copy(update={
        "admin_authentication": AdminAuthConfig(mode="jwt", jwks_url="https://identity.example/jwks"),
        "oidc": namespace_settings.oidc.model_copy(update={"issuer_url": LOCAL_DEVELOPMENT_ISSUER}),
        "mcp": namespace_settings.mcp.model_copy(update={"auth_mode": "oidc", "permission_group_claim": "filesystem_groups"}),
    })
    with filesystem_client(create_app(settings, user_verifier=LocalIssuerVerifier(), admin_verifier=LocalIssuerVerifier())) as http:
        yield http


def shared_for_user(http: FilesystemHttp, name: str, issuer: str = LOCAL_DEVELOPMENT_ISSUER) -> SharedNamespaceView:
    database = http.runtime.persistence_runtime.database
    management = create_filesystem_namespace_management(database=database, issuer=issuer)
    created = http.client.portal.call(management.create, CreateSharedNamespace(
        name=name, access_changes=[http.client.portal.call(namespace_access, database, "team", "read_write")],
    ))
    assert isinstance(created, SharedNamespaceView)
    return created


def test_admin_delete_removes_only_target_from_admin_and_rest_discovery(namespace_http: FilesystemHttp) -> None:
    client = namespace_http.client
    target = shared_for_user(namespace_http, "Unused")
    other = shared_for_user(namespace_http, "Other")
    before = {entry["id"] for entry in client.get(f"{BASE}/namespaces").json()["namespaces"]}
    assert {str(target.id), str(other.id)} <= before
    assert client.get(f"{BASE}/nodes/{target.root_node_id}").status_code == 200

    body = {**CURRENT, "namespace_id": str(target.id)}
    assert client.request("DELETE", f"{PATH}/{target.id}", json={
        "expected_revision": target.revision, "expected_root_revision": target.root_revision,
    }).status_code == 405
    pending = client.post(REVIEWS, json=body, headers=WEB).raise_for_status().json()
    assert pending["operation"] == "delete_namespace"
    assert pending["target"] == {
        "namespace_id": str(target.id), "name": target.name,
        "revision": target.revision, "root_revision": target.root_revision,
    }
    path = f"{REVIEWS}/{pending['interaction_id']}"
    wrong = path.replace(REVIEWS, CONNECTOR_REVIEWS)
    assert client.get(wrong, headers=WEB).status_code == 404
    approval = {"decision": "approve"}
    assert client.post(wrong + "/decision", json=approval, headers=WEB).status_code == 404
    assert client.get(path, headers=WEB).json() == pending
    response = client.post(path + "/decision", json=approval, headers=WEB)
    assert response.raise_for_status().json()["receipt"] == {"namespace_id": str(target.id), "deleted": True}
    assert response.headers["cache-control"] == "no-store"
    repeated = client.post(REVIEWS, json=body, headers=WEB)
    assert repeated.status_code == 404
    assert repeated.json() == {"detail": {"code": "namespace_not_found"}}
    assert client.get(f"{BASE}/nodes/{target.root_node_id}").status_code == 403
    assert {entry["id"] for entry in client.get(f"{BASE}/namespaces").json()["namespaces"]} == before - {str(target.id)}
    assert {entry["id"] for entry in client.get(PATH).json()["namespaces"]} == {str(other.id)}


def test_content_writer_is_not_authorized_to_delete_namespace(namespace_http: FilesystemHttp) -> None:
    client = namespace_http.client
    client.headers["Authorization"] = "Bearer bob"
    root = str(shared_for_user(namespace_http, "Team files").root_node_id)
    target = next(entry for entry in client.get(f"{BASE}/namespaces").json()["namespaces"] if entry["root_node_id"] == root)
    assert "write" in target["permissions"]
    response = client.post(REVIEWS, json={**CURRENT, "namespace_id": target["id"]}, headers=WEB)
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "not_found"}}
    assert client.get(f"{BASE}/nodes/{root}").status_code == 200


@pytest.mark.parametrize("target_kind,status,code", [
    ("unknown", 404, "namespace_not_found"),
    ("personal", 404, "namespace_not_found"),
    ("foreign", 503, "namespace_unavailable"),
])
def test_delete_checks_eligibility_and_issuer_before_revisions(
    namespace_http: FilesystemHttp, target_kind: str, status: int, code: str,
) -> None:
    client = namespace_http.client
    if target_kind == "unknown":
        target_id = str(uuid4())
    elif target_kind == "personal":
        target_id = next(entry["id"] for entry in client.get(f"{BASE}/namespaces").json()["namespaces"] if entry["kind"] == "personal")
    else:
        foreign = shared_for_user(namespace_http, "Foreign", issuer="foreign")
        target_id = str(foreign.id)
    response = client.post(REVIEWS, headers=WEB, json={**CURRENT, "namespace_id": target_id, "expected_revision": 99})
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code
    assert response.headers["cache-control"] == "no-store"
    if target_kind == "personal":
        assert target_id in {entry["id"] for entry in client.get(f"{BASE}/namespaces").json()["namespaces"]}
    elif target_kind == "foreign":
        management = create_filesystem_namespace_management(database=namespace_http.runtime.persistence_runtime.database, issuer="foreign")
        assert client.portal.call(management.list) == [foreign]


@pytest.mark.parametrize("field,value,reason", [
    ("expected_root_revision", None, "missing"),
    ("expected_revision", None, "missing"),
    ("namespace_id", "invalid", "uuid_parsing"),
    ("issuer", "foreign", "extra_forbidden"),
    ("expected_root_revision", "1", "int_type"),
    ("expected_revision", True, "int_type"),
    ("expected_revision", 0, "greater_than"),
])
def test_namespace_review_rejects_malformed_fields(field: str, value: object, reason: str) -> None:
    body: dict[str, object] = {**CURRENT, "namespace_id": str(uuid4())}
    PrepareNamespaceReview.model_validate(body)
    if value is None:
        del body[field]
    else:
        body[field] = value

    with pytest.raises(ValidationError) as rejected:
        PrepareNamespaceReview.model_validate(body)

    issue, = rejected.value.errors()
    assert issue["loc"] == (field,)
    assert issue["type"] == reason


@pytest.mark.parametrize("body,status,code", [
    ({**CURRENT, "expected_revision": True}, 422, "invalid_action_review_request"),
    ({**CURRENT, "expected_revision": 2}, 409, "namespace_revision_conflict"),
    ({**CURRENT, "expected_root_revision": 2}, 409, "namespace_root_revision_conflict"),
])
def test_delete_requires_both_current_positive_integer_revisions(
    namespace_http: FilesystemHttp, body: dict[str, object], status: int, code: str,
) -> None:
    client = namespace_http.client
    target = shared_for_user(namespace_http, "Unused")
    assert (target.revision, target.root_revision) == (1, 1)
    response = client.post(REVIEWS, headers=WEB, json={**body, "namespace_id": str(target.id)})
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code
    assert response.headers["cache-control"] == "no-store"
    management = create_filesystem_namespace_management(
        database=namespace_http.runtime.persistence_runtime.database, issuer=LOCAL_DEVELOPMENT_ISSUER,
    )
    assert client.portal.call(management.list) == [target]


@pytest.mark.parametrize("visible", [True, False])
def test_stored_children_block_admin_deletion_even_without_content_access(
    namespace_http: FilesystemHttp, visible: bool,
) -> None:
    client = namespace_http.client
    target = shared_for_user(namespace_http, "Team files")
    root_path = f"{BASE}/nodes/{target.root_node_id}"
    response = upload_file(client, f"{root_path}/uploads", "empty", b"")
    assert response.status_code == 201
    child_path = f"{BASE}/nodes/{response.json()['id']}"
    headers = {} if visible else {"Authorization": "Bearer outsider"}
    if not visible:
        assert client.get(child_path, headers=headers).status_code == 403

    deleted = client.post(REVIEWS, json={**CURRENT, "namespace_id": str(target.id)}, headers={**WEB, **headers})

    assert deleted.status_code == 409
    assert deleted.json()["detail"]["code"] == "namespace_not_empty"
    assert client.get(child_path).status_code == 200
    assert client.get(root_path).status_code == 200


def test_pending_upload_blocks_namespace_deletion(namespace_http: FilesystemHttp) -> None:
    client = namespace_http.client
    target = shared_for_user(namespace_http, "Team files")
    uploads_path = f"{BASE}/nodes/{target.root_node_id}/uploads"
    created = client.post(uploads_path, json={"name": "pending", "size_bytes": 0, "metadata": {"content_type": {}, "attributes": {}}})
    assert created.status_code == 201

    body = {**CURRENT, "namespace_id": str(target.id)}
    deleted = client.post(REVIEWS, headers=WEB, json=body)

    assert deleted.status_code == 409
    assert deleted.json() == {"detail": {"code": "namespace_active_uploads"}}
    assert deleted.headers["cache-control"] == "no-store"
    assert client.get(created.headers["location"]).status_code == 200
