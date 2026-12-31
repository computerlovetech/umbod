import pytest
from starlette.routing import Mount

from tests.support.connector_permissions import register_group_with_grants
from tests.support.downstream_mcp_stores import create_downstream_mcp_stores_for_test
from tests.support.observed_grant_users import observe_grant_user
from tests.support.skill_grant_persistence import publish_skills
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.support.user_target_http import ISSUER as _ISSUER, user_http as user_http
from tests.umbod.rest.mcp_permissions.assignable_support import AdminPermissionHttp
from tests.umbod.rest.user_catalogue.managed_inventory import publish_colliding_tools, publish_managed_inventory
from umbod.core.callers import AuthenticationProvenance, CallerContext, CallerSnapshot, GroupMembership
from umbod.core.filesystem.namespaces import CreateSharedNamespace, SharedNamespaceView
from umbod.core.filesystem.stores.namespaces import DatabaseNamespaceRegistry
from umbod.core.group_grants.registry import configured_identities
from umbod.core.identity_directory.schema import USER_TABLE
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.caller import caller_context_from_claims
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.authentication.membership import get_verified_caller_snapshot

_TARGETS = "/api/admin/permissions/targets"
_USERS = "/api/admin/identity-directory/users"


def test_foreign_user_grant_replacement_is_not_found(user_http: AdminPermissionHttp) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    foreign = client.portal.call(observe_grant_user, factories.persistence_runtime.database, "other", "private-one", "A")
    response = client.put(f"{_TARGETS}/user/{foreign}/connector-grants", json={"expected_revision": 0, "direct": []})
    assert response.status_code == 404
    assert response.json() == {"detail": "Permission target not found"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("provenance", [
    AuthenticationProvenance.UPSTREAM_VERIFIED, AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
], ids=["foreign-issuer", "unverified-upstream"])
def test_ineligible_admin_cannot_see_or_use_user_grants_by_known_id(
    user_http: AdminPermissionHttp, provenance: AuthenticationProvenance,
) -> None:
    client, app, factories, counts = user_http
    assert client.portal is not None
    user_id = client.portal.call(observe_grant_user, factories.persistence_runtime.database, _ISSUER, "reader", "Reader")
    path = f"{_TARGETS}/user/{user_id}/connector-grants"
    assert client.get(path).status_code == 200
    kinds = {target["kind"] for target in client.get(_TARGETS).json()["targets"]}
    assert "user" in kinds
    counts.reset()
    def ineligible() -> CallerContext:
        issuer = "other" if provenance is AuthenticationProvenance.UPSTREAM_VERIFIED else _ISSUER
        return caller_context_from_claims(JwtClaims(claims={"iss": issuer, "sub": "reader"}), provenance)

    app.dependency_overrides[get_caller_context] = ineligible
    catalogue = client.get(_TARGETS)
    assert {target["kind"] for target in catalogue.json()["targets"]} == kinds - {"user"}
    assert client.get(_USERS).status_code == 401
    assert client.get(f"{_USERS}/{user_id}").status_code == 401
    assert client.get(path).status_code == 404
    denied = client.put(path, json={"expected_revision": 0, "direct": []})
    assert denied.status_code == 404
    assert denied.headers["cache-control"] == "no-store"
    assert counts.reads[USER_TABLE.name] == 0
    assert not counts.writes


def test_simulated_admin_cannot_browse_observed_users(admin_permission_http: AdminPermissionHttp) -> None:
    client, _, _, counts = admin_permission_http
    counts.reset()
    response = client.get(_USERS)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert counts.reads[USER_TABLE.name] == 0


def test_user_connector_replacement_drives_catalogue_and_provider_choices(user_http: AdminPermissionHttp) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    user_id = client.portal.call(observe_grant_user, database, _ISSUER, "reader", "Reader")
    connector_id = client.portal.call(publish_managed_inventory, database, False)
    base = f"{_TARGETS}/user/{user_id}"
    capability = {"connector_id": connector_id, "capability_kind": "tool", "capability_key": "greet"}
    grants = client.put(f"{base}/connector-grants", json={"expected_revision": 0, "direct": [capability]})
    assert grants.status_code == 200, grants.text
    assert grants.json()["inherited"] == []
    assert grants.json()["direct"] == [capability]
    path = f"{base}/tool-exposure"
    exposure = client.get(path).json()
    choices = [{"provider_key": f"connector:{connector_id}", "mode": "deferred"}]
    saved = client.put(path, json={"expected_etag": exposure["etag"], "enabled": True, "overrides": choices})
    assert saved.status_code == 200, saved.text
    assert saved.json()["overrides"] == choices
    assert saved.json()["providers"][0]["operations"][0]["source"] == "target"
    assert client.get(path).json() == saved.json()
    catalogue = client.get("/api/me/connectors")
    assert catalogue.status_code == 200, catalogue.text
    assert catalogue.headers["cache-control"] == "no-store"
    [connector] = catalogue.json()["connectors"]
    assert connector["connector_id"] == connector_id
    assert [entry["key"] for entry in connector["capabilities"]] == ["greet"]
    assert client.get("/api/me/connectors", headers={"Authorization": "Bearer ordinary"}).json()["connectors"] == []
    revoked = client.put(f"{base}/connector-grants", json={"expected_revision": grants.json()["revision"], "direct": []})
    assert revoked.status_code == 200
    assert client.get("/api/me/connectors").json()["connectors"] == []


def test_catalogue_isolates_scopes_and_honors_user_exposure_during_gateway_collision(
    user_http: AdminPermissionHttp,
) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    user_id = client.portal.call(observe_grant_user, database, _ISSUER, "reader", "Reader")
    connector_id = client.portal.call(publish_managed_inventory, database, False)
    stores = client.portal.call(create_downstream_mcp_stores_for_test, "grant-user-secret", database)
    client.portal.call(publish_colliding_tools, stores, True)
    client.portal.call(
        register_group_with_grants, database, "team", (), (ConnectorCapabilityRef(connector_id, "tool", "greet"),),
    )
    base = f"{_TARGETS}/user/{user_id}"
    capability = {"connector_id": connector_id, "capability_kind": "prompt", "capability_key": "greet"}
    grant_path = f"{base}/connector-grants"
    tool = {**capability, "capability_kind": "tool"}
    grants = client.put(grant_path, json={"expected_revision": 0, "direct": [tool, capability]}).raise_for_status().json()
    path = f"{base}/tool-exposure"
    choices = [{"provider_key": f"connector:{connector_id}", "mode": "deferred"}]
    body = {"expected_etag": client.get(path).json()["etag"], "enabled": True, "overrides": choices}
    client.put(path, json=body).raise_for_status()
    personal = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/me")
    caller = caller_context_from_claims(JwtClaims(claims={"iss": _ISSUER, "sub": "reader"}), AuthenticationProvenance.UPSTREAM_VERIFIED)
    snapshot = CallerSnapshot(caller=caller, groups=GroupMembership(group_ids=("team",)), direct_grants_allowed=True)

    def capture() -> CallerSnapshot:
        return snapshot

    def kinds() -> set[str]:
        catalogue = client.get("/api/me/connectors").raise_for_status().json()
        [connector] = catalogue["connectors"]
        return {entry["kind"] for entry in connector["capabilities"]}

    personal.dependency_overrides[get_verified_caller_snapshot] = capture
    assert kinds() == {"prompt"}
    snapshot = snapshot.model_copy(update={"direct_grants_allowed": False})
    assert kinds() == {"tool"}
    snapshot = snapshot.model_copy(update={"direct_grants_allowed": True})
    assert kinds() == {"prompt"}
    client.put(path, json={"expected_etag": client.get(path).json()["etag"], "enabled": True, "overrides": []}).raise_for_status()
    assert kinds() == {"prompt", "tool"}
    client.put(grant_path, json={"expected_revision": grants["revision"], "direct": []}).raise_for_status()
    assert kinds() == {"tool"}


def test_user_skills_and_namespaces_are_direct_replacements_without_activation(user_http: AdminPermissionHttp) -> None:
    client, _, factories, _ = user_http
    assert client.portal is not None
    database = factories.persistence_runtime.database
    user_id = client.portal.call(observe_grant_user, database, _ISSUER, "reader", "Reader")
    source = client.portal.call(configure_skill_source, database)
    client.portal.call(publish_skills, DatabaseSkillSnapshotStore(database, registry=configured_identities(_ISSUER).registry), source, "approved", "triage")
    skill = {"source_id": str(source.id), "name": "triage"}
    namespace = client.portal.call(
        DatabaseNamespaceRegistry(database).create, CreateSharedNamespace(name="Reports"), _ISSUER,
    )
    assert isinstance(namespace, SharedNamespaceView)
    assignment = {"namespace_id": str(namespace.id), "access": "read"}
    for domain, body in (
        ("skill-grants", {"direct": [skill]}),
        ("filesystem-grants", {"direct": [assignment], "node_shares_enabled": True}),
    ):
        path = f"{_TARGETS}/user/{user_id}/{domain}"
        initial = client.get(path)
        assert initial.status_code == 200, initial.text
        assert initial.json()["requires_opt_in"] is False
        saved = client.put(path, json={"expected_etag": initial.json()["etag"], "enabled": True, **body})
        assert saved.status_code == 200, saved.text
        assert client.get(path).json() == saved.json()
        if domain == "skill-grants":
            assert saved.json()["direct"] == [skill]
            assert saved.json()["inherited"] == []
        else:
            assert initial.json()["node_share_control"] is False
            assert saved.json()["node_share_control"] is False and saved.json()["node_shares_enabled"] is True
            assert saved.json()["namespaces"][0]["direct"] == "read"
            assert saved.json()["namespaces"][0]["inherited"] == []
